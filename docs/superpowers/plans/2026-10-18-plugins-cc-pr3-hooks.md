# Plugins CC parity PR 3 (hooks, code hooks, events channel) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A trusted Claude Code plugin hook behaves in Ziro as in Claude Code: the D42 and D78 event map (24 CC events: new `HookEvent.subagent_start`, `post_compact`, `permission_request` and the 11 D78 members `setup`, `prompt_expansion`, `permission_denied`, `post_tool_batch`, `message_display`, `task_created`, `task_completed`, `stop_failure`, `instructions_loaded`, `pre_model_switch`, `post_model_switch`, all fired at real seams), the D79 handler-type matrix, D43 matchers, the D44 exit code and JSON output table, D45 plain-stdout context, the D46 10,000-char cap with overflow file, the D47 re-send rule, the D48 handler types (`command` shell and exec form, `http`, `mcp_tool`, `prompt`), the D49 handler fields, D50 concurrent execution and merge, D100 opt-in `parallel` groups for Ziro's own YAML and code hooks, D51 stdin, V4 env vars (`CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`, `CLAUDE_PROJECT_DIR`, plus the `CLAUDE_PLUGIN_OPTION_<KEY>` hook point PR 4 fills), D35 skill hooks; plus D27 to D30: Python code hooks (`Hook(event, matcher, fn)`), the `agent.events` `EventChannel` with observing and deciding subscribers, chain order code hooks, deciding subscribers, native YAML hooks, plugin hooks, and the `HONORED_VERBS` matrix. `session_start` and `pre_turn` move out of `agent_node` into a `hooks` `ContextProvider` (spec 6.2); a Stop hook continuation loops back to `agent` before `output_guard` and `memory_post`. D96: `/clear` and `/compact [instructions]` exist in the TUI and REPL, so `SessionStart` source `clear`, `SessionEnd` reason `clear` and `PreCompact`/`PostCompact` trigger `manual` are produced. D89: `transcript_path` stays omitted, with the gap recorded.

**Architecture:** `ziro.hooks.cc` (new, import-light) owns every Claude Code rule: event map, matcher, `if` rule, handler model `CcHandler` (carried on `HookSpec.cc`, hidden from the JSON schema), stdin builder, the four handler runners and the output translator `cc_decision`. `ziro.hooks.runner.HookRunner` becomes the single executor and publisher: it runs code hooks, deciding subscribers, native hooks (sequential, short-circuit, except hooks marked `parallel: true`, which run as one concurrent group at the first one's position, D100) and then all matching Claude Code hooks concurrently on a thread pool, merges them (D50), filters every decision through `HONORED_VERBS`, caps context, and publishes one `LifecycleEvent` to `ziro.hooks.events.EventChannel`. Call sites build contexts through one helper, `ziro.hooks.models.hook_context`. `ziro.graph.graph.build_hook_runner` builds the one runner a top-level session uses for the graph, the spawn context (`subagent_start`/`subagent_stop`) and `session_end`, so plugin hooks reach every event. `HooksContextProvider` (`ziro.context.providers`, key `hooks`, order 15) fires `session_start` and `pre_turn` through `HookRunner.arun` and blocks the turn by raising `TurnBlocked`, which the context node turns into a refusal routed to `END`.

**Tech Stack:** Python 3.11/3.12, LangGraph 1.2, pydantic 2.13 (`SkipJsonSchema`), httpx 0.28, stdlib `subprocess`/`concurrent.futures`/`threading`/`asyncio`/`fnmatch`/`re`, loguru, pytest (plain `async def test_*` runs via `tests/conftest.py`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md`: D9, D10, D20, D27 to D30, D35, D42 to D51, D75 (as amended by D96), D76, D78 to D80 (section 13.8), D89, D96, D100 and D104 (section 13.9), sections 2, 4 (hook row), 6.1 to 6.5, 10; sections 13 and 14 override everything earlier. Fix list `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md`: PR 3 (H1 to H7, V4) and "Cross-cutting rules for every PR". Runbook: `docs/superpowers/plans/2026-10-18-plugins-cc-runbook.md`.

**Preconditions:**
- PR 1 and PR 2 are built; branch `feat/plugins-cc-2-agents-commands` exists locally. Before Task 1: `git switch feat/plugins-cc-2-agents-commands && git switch -c feat/plugins-cc-3-hooks`; `git status --short` prints nothing (stop otherwise).
- Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/`. Locate code by symbol, never by line number (PR 1 and PR 2 changed these files).
- Verify the consumed section 14 names exist; stop with a run-log entry if any grep prints nothing:
  `grep -n "def expand_plugin_vars\|def plugin_data_dir" packages/ziro-core/src/ziro/plugins/vars.py`;
  `grep -n "def ziro_to_cc\|def cc_tool_input\|def ziro_tool_args" packages/ziro-core/src/ziro/plugins/tool_map.py`;
  `uv run python -c "from ziro.plugins.frontmatter import parse_skill_frontmatter, SkillFrontmatter; print('ok')"` (PR 2 defines them in `ziro/skills/frontmatter.py` and re-exports them here, D86, so a grep of this file would not find the definitions);
  `grep -n "import_errors" packages/ziro-core/src/ziro/plugins/models.py`;
  `grep -n "def _hook_components" packages/ziro-core/src/ziro/plugins/manifest.py` (PR 1's hook component builder, which Task 9 edits) and `grep -n '"handler"' packages/ziro-core/src/ziro/plugins/manifest.py` (PR 1 Decision 23 payload key).
- Baseline: `.nightly/baseline-failures.txt` from the runbook's "Setup (once)" exists (it is created before PR 1). Record the "PR 3 start commit" (`git rev-parse HEAD`) in the run log.
- Impact scan before (read-only, the server's real install): `mkdir -p .nightly && python scripts/plugins_cc_scan.py --json > .nightly/pr3-scan-before.json`, then run the Task 20 Step 4 inventory script and save its output as `.nightly/pr3-hooks-before.txt` (it only reads; on the PR 2 tip `ziro.hooks.cc` does not exist yet, so the script prints `cc module: absent` and the per-event counts from the old `discovery._CC_TO_ZIRO_EVENT`).

## Global Constraints

- No em-dashes in user-facing text (notices, refusal text, tool-result text, docstrings, log lines, AGENTS.md, PR body).
- Never write stdout or stderr from the graph background thread. Hook processes run with `capture_output=True`; their output is data, never printed. New engine code logs with `from loguru import logger`, never `print`, never stdlib `logging`.
- `RunnableConfig` injects only when annotated exactly `RunnableConfig`; node signatures stay `(state: AgentState, config: RunnableConfig)`; tests pass config as the second argument.
- Provider and model resolve as one pair: the `prompt` handler uses the active provider (`configurable["provider"]`, else `get_default_provider()`) with that provider's `fast_execution` tier (`resolve_tier_model("fast_execution", provider)`).
- A subagent evaluates its own permission policy; nothing here widens a child. Plugin and code hooks stay top-level only (child builds keep native hooks, as today); the F06 permission gate in `dynamic_tool_node` still runs before every `pre_tool` hook, so no hook verdict can pass a Ziro deny.
- Trust: every plugin hook (hooks.json, manifest, skill) surfaces only when `trust.plugin_dangerous_allowed(plugin_id, dir, headless=...)`; force-inert under `ZIRO_STRICT_SECURITY` and headless. Unchanged.
- Keep `uv run mypy .` green; no new declared `Any`. New fields and functions use concrete types (`object`, `Mapping[str, object]`). Existing `Any` annotations in `hooks/models.py` (`HookContext.state/config/tool_args/tool_result`, `HookDecision.payload`, `HookOutcome.payload`) are not edited by this PR and stay as they are.
- `ziro.hooks.cc` and `ziro.hooks.models` import only stdlib, pydantic and `ziro.hooks.models` at module level (`ziro/plugins/manifest.py` imports `ziro.hooks.cc` inside `_hook_components` only, function-local, so PR 1's import-light rule for `manifest.py` holds); `ziro.plugins.*`, `ziro.core.*`, `ziro.llm.*`, `ziro.permissions.*` and `httpx` are imported inside functions.
- `ziro-core` never imports `ziro_cli`.
- Tests are hermetic: hand-built tmp fixture plugins only, `ZIRO_HOME` and `ZIRO_WORKSPACE` set to tmp dirs where trust or state is touched, the conftest empty-registry seed stays, `claude_code_dir=` always passed explicitly. Never read the real `~/.claude`. Hook scripts in tests are Python files run in exec form (`command: sys.executable`, `args: [script]`); tests that need bash use the existing skip pattern from `tests/test_plugin_hooks.py::test_run_shell_use_bash_expands_env`.
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- Commits: one per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes and include this plan file in the commit. Push and open the PR only in Task 20.

## Hook call sites after this PR (the full map)

| Event | Fired in (symbol) | Runner call | Honored verbs and effect |
|---|---|---|---|
| `session_start` | `ziro/context/providers.py::HooksContextProvider.snapshot` (moved out of `ziro/graph/nodes.py::make_agent_node.agent_node`); source `clear` after `/clear` (Task 19b) | `arun` | context (pinned once per thread) |
| `pre_turn` | same provider, every turn start | `arun` | deny or interrupt raises `TurnBlocked` (refusal, route to END); context (per turn) |
| `pre_model` / `post_model` | `agent_node`, around `llm_with_tools.invoke` (unchanged position) | `run` | notify only |
| `post_turn` | `agent_node`, final reply without tool calls | `run` | deny = continue the turn (Stop); context joins the continuation |
| `pre_tool` | `ziro/graph/nodes.py::make_dynamic_tool_node.dynamic_tool_node`, after the F06 gate | `arun` | deny, modify args, interrupt (degrade to notice; `payload["hitl"]` raises the HITL prompt), context appended to that tool result |
| `permission_request` | `dynamic_tool_node`, F06 `ask` branch, before `request_permission` | `arun` | deny answers no; `payload["behavior"] == "allow"` answers yes; modify args |
| `post_tool` | `dynamic_tool_node`, after a successful `ainvoke` and (new) in the exception branch with `tool_error=True` | `arun` | modify result, context appended |
| `pre_compact` | `ziro/compaction/node.py::make_compaction_node.compaction_node`; trigger `auto`, or `manual` for `/compact` (Task 19b) | `run` | deny skips this compaction |
| `post_compact` | same node, after the summary is computed; same trigger | `run` | notify only (notices) |
| `subagent_start` | `ziro/subagents/orchestrator.py::run_subagent`, before the model-candidate loop | `arun` | context appended to the child's task |
| `subagent_stop` | `run_subagent`, after each child `ainvoke` | `arun` | deny = re-invoke the child with the reason (at most 10 times) |
| `notification` | `ziro/graph/interrupts.py::_fire_notification` (from `raise_interrupt`, the HITL raise point) | `run` | notify only |
| `session_end` | `ziro/runtime/runner.py::fire_session_end` (from `TurnRunner._fire_session_end` at teardown, reason `other`; from `TurnRunner.clear_conversation` and `ChatSession.clear_conversation` for `/clear`, reason `clear`, Task 19b) | `run` | notify only |
| `setup` (D78) | `ziro/hooks/setup.py::fire_setup` (trigger `maintenance`, called by PR 5 after `ziro plugin update <id>`), and `fire_setup_init` from `HooksContextProvider.snapshot` (trigger `init`) | `run` | notify only (output discarded) |
| `prompt_expansion` (D78) | `HooksContextProvider.snapshot`, before `pre_turn`, when the turn's human message carries PR 2's `ziro_plugin_command` tag | `arun` | deny raises `TurnBlocked`; context (that turn) |
| `permission_denied` (D78) | `dynamic_tool_node`, the F06 `decision.action == "deny"` branch | `arun` | modify `payload["retry"]` appends the retry sentence |
| `post_tool_batch` (D78) | `dynamic_tool_node`, after the `for tc in last.tool_calls` loop, before the node returns | `arun` | deny or interrupt ends the turn (route to END); context appended once |
| `message_display` (D78) | `ziro/hooks/display.py::display_text`, called by `TurnRunner.display_reply` (TUI `ZiroTUI._drive`, `-p` `print_once`) and the REPL `ziro_cli/main.py::chat` | `run` (in a worker thread) | modify `payload["display_content"]` replaces only the printed text |
| `task_created`, `task_completed` (D78) | `dynamic_tool_node`, the `isinstance(result, Command)` branch for `tasks:write_todos` / `tasks:update_todo` | `arun` | deny rejects the item or keeps it incomplete |
| `stop_failure` (D78) | `make_agent_node.agent_node`: the model-call loop's escaping exception and the `failed` fallback path | `run` | notify only |
| `instructions_loaded` (D78) | `HooksContextProvider.snapshot`, at the `session_start` point, when `AgentsMdProvider` would load a file (`ziro/agents_md.py::find_agents_md`) | `fire_async` | notify only |
| `pre_model_switch` (D78) | `TurnRunner.switch_model(source=...)` and `ChatSession.rebuild_for_model(source=...)` before the swap | `arun` | deny refuses; interrupt asks the human |
| `post_model_switch` (D78) | same two methods after the swap (`command`/`picker`), `TurnRunner.switch_thread` / `ChatSession.switch_thread` on a restored pair (`resume`), `orchestrator.run_subagent` candidate failover (`auto`) | `arun` / `fire_async` | context, delivered once by the `hooks` provider |

`ziro/agent.py::create_agent` takes `Hook` objects beside `HookSpec`s (Task 8); `Agent.events` is the channel.

## Decisions made where the spec is open

1. **`Hook` name clash (D76).** `ziro/hooks/registry.py` already has a class `Hook` (the built spec plus callable). It is renamed `BuiltHook`; `Hook` in `ziro/hooks/models.py` is the D27 code hook (section 14). `tests/test_plugin_hook_gate.py` changes only its import and constructor name.
2. **Where CC handler data lives.** `HookSpec` gains `cc: SkipJsonSchema[CcHandler | None] = None` (hidden from the published `hooks` schema: it is plugin-internal, never written in `hooks.yaml`). A spec with `cc` set runs through `ziro.hooks.cc.run_cc_hook`; a legacy spec with `stdin="claude_code"` and no `cc` keeps `callables._run_shell` but uses `cc_stdin` and `cc_decision`.
3. **Raw handler on the component.** PR 1 (its Decision 23) already stores the raw CC handler object as payload key `handler` (a plain dict with every key: `async`, `onFailure`, `statusMessage`, `if`, `url`, `headers`, `allowedEnvVars`, `server`, `tool`, `input`, `prompt`, ...). Task 9 only sets that component's `grants` from `cc_hook_grants` and appends the import notes in PR 1's builder `manifest._hook_components`. `CcHandler` is built from `payload["handler"]`, falling back to `payload["command"]`, `payload["hook_type"] or payload["type"]`, `payload["args"]`, `payload["timeout"]`, `payload["shell"]` when `handler` is absent.
4. **Hook import notes** (all owned by PR 3, appended in that same builder, a string already in the list is not added twice): `hook event <Event> is not supported in Ziro` (D42, exact; every CC event outside the 24, including the nine D80 events); `agent hooks are not run in Ziro; use a prompt hook for a model decision` (D79, exact; replaces the old `hook type "agent"` wording); `<type> hooks are not supported on <Event>` (D79, exact: a known type that the event's D79 row does not allow, for example `prompt hooks are not supported on SessionStart`); `hook type "<t>" is not supported in Ziro` (any other unknown type); `CLAUDE_ENV_FILE is not provided to Setup hooks in Ziro` (D78 Setup row, once per plugin, when a `Setup` handler's `command` or `args` mention `CLAUDE_ENV_FILE`); `asyncRewake is not supported in Ziro; the hook runs as async`; `hook "if" rule <rule> is not supported in Ziro; the hook is skipped`. Unknown handler keys (`commandWindows`, `rewakeMessage`, `rewakeSummary`) are ignored silently. A handler that gets a skip note never becomes a `HookSpec`.
5. **Exec form** is `command` (the program, resolved with `shutil.which` so a `.cmd` shim works on Windows) plus `args` (a list): argv `[which(command) or command, *args]`, each element through `expand_plugin_vars`; no shell. `shell` is ignored with `args`.
6. **Shell form.** `shell: "bash"` (and the default) uses `ziro.tools.shell._resolve_bash(ShellConfig())` plus the command as one argv element; `shell: "powershell"` (and the default on Windows when no bash resolves) uses `[shutil.which("pwsh") or shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-Command", cmd]`. Missing interpreter is a non-blocking error. `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}`, `${CLAUDE_PROJECT_DIR}` in the command text are expanded by `expand_plugin_vars` at run time (forward slashes, PR 1), so non-bash shells see real paths; the same three are also exported as env vars (OS-native `str(path)`).
7. **Env (V4).** Per call: an allowlist of `os.environ` (PATH, HOME, USER, locale and `LC_*`, `XDG_*`, TMP*, the Windows basics, `HTTP(S)_PROXY`, `ALL_PROXY`, `NO_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`; no provider keys, tokens or `ZIRO_*`; amended after the PR 3 security review, a plugin that needs another variable sets it in `HookSpec.env`, and a user opt-in list such as `hooks.env_passthrough` is a follow-up) + `HookSpec.env` + `CLAUDE_PROJECT_DIR` (= `ctx.config["workspace"]`, else `ziro.core.paths.resolve_workspace_root()`) + `CLAUDE_PLUGIN_ROOT` + `CLAUDE_PLUGIN_DATA` (`plugin_data_dir(plugin_id)`, created lazily by PR 1's helper, computed at run time, not at fold time) + `ziro.hooks.cc.plugin_option_env(plugin_id)`, which returns `{}` in PR 3 and is the documented hook point PR 4 fills with `CLAUDE_PLUGIN_OPTION_<KEY>` values. Working dir: the project dir when it exists, else inherited.
8. **Timeouts (D49).** `CcHandler.timeout` (seconds) when set; else 10 for `MessageDisplay` (D78); else 30 for `prompt` handlers and for `UserPromptSubmit`; else 600. A `command` timeout kills the direct child (`subprocess.run(timeout=)`); process-tree kill is not added (`ponytail:` comment).
9. **Concurrency.** One module pool `ziro.hooks.runner._CC_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ziro-hook")`. `async` (and `asyncRewake`) handlers start on a daemon `threading.Thread` and their result is dropped (allow). Identical handlers in one run (same `plugin_id`, `hook_type`, `command`, `args`, `url`, `server`, `tool`, `prompt`) run once; the first in declaration order is kept.
10. **Merge (D50) inside the Claude Code group:** decisions in declaration order; the first `deny` wins; else the first `interrupt`; else every `modify` folds in order (last `updatedInput`/`updatedToolOutput` wins); contexts and notices concatenate in order. Code hooks, deciding subscribers and native hooks stay sequential with today's short-circuit (a deny or interrupt stops the chain before the Claude Code group runs, D30), except the opt-in `parallel` groups of Decision 35 (D100).
11. **`HONORED_VERBS`** (`HonoredVerb = Literal["allow", "deny", "modify", "interrupt", "context"]`; `context` means a non-empty `HookDecision.context` is used):
    `session_start` {allow, context}; `pre_turn` {allow, deny, interrupt, context}; `post_turn` {allow, deny, context}; `pre_tool` {allow, deny, modify, interrupt, context}; `post_tool` {allow, modify, context}; `permission_request` {allow, deny, modify}; `pre_compact` {allow, deny}; `subagent_start` {allow, context}; `subagent_stop` {allow, deny, context}; D78: `prompt_expansion` {allow, deny, context}; `permission_denied` {allow, modify} (modify carries only `payload={"retry": True}`); `post_tool_batch` {allow, deny, interrupt, context}; `message_display` {allow, modify} (modify carries only `payload={"display_content": str}`); `task_created` {allow, deny}; `task_completed` {allow, deny}; `pre_model_switch` {allow, deny, interrupt}; `post_model_switch` {allow, context}; `pre_model`, `post_model`, `post_compact`, `notification`, `session_end`, `setup`, `stop_failure`, `instructions_loaded` {allow}. A verb outside the set is logged once per (event, verb, hook name) with `logger.warning` and becomes `allow` (payload dropped); a context on an event without `context` is dropped. Applies to every hook kind, native included (today's call sites discarded those verbs, so no bundled hook changes behavior: all bundled hooks are `pre_tool`/`post_tool`). `Hook(...)` and `subscribe(decide=True)` on an event whose set is `{allow}` raise `ValueError` at construction.
12. **Approving a permission prompt.** A hook says "approve" with `HookDecision(verb="allow", payload={"behavior": "allow"})` (the CC translator emits exactly this for `decision.behavior: "allow"`); `allow` payloads and `modify` payload key `behavior` merge into `HookOutcome.payload`. A plain `allow` is "no verdict". `permission_request` approval never answers the git overlay's destructive ask (`git_kind == "destructive"` always prompts the human), and an approval by hook is one-shot (no grant is persisted).
13. **PreToolUse order.** `pre_tool` hooks keep running after the F06 gate (and after an F06 HITL approval). `permissionDecision: "allow"` therefore cannot skip a Ziro `ask` (Ziro policy is the ceiling); `"ask"` raises `request_permission` with reason `A plugin hook asks to confirm: <reason>` (marker `payload["hitl"] is True`); a native `interrupt` without the marker keeps today's degrade-to-notice.
14. **Context placement.** `pre_tool` and `post_tool` context (D44 `additionalContext`, PostToolUse exit-2 stderr, PostToolUse `decision: "block"` reason) is appended to that call's `ToolMessage` text as `"\n\n" + text` (Command results get none). `session_start` and `pre_turn` context goes to the `hooks` context section. `subagent_start` context is appended to the child's task (`task + "\n\n" + text`). `post_turn`/`subagent_stop` context joins the continuation message; without a block it is dropped.
15. **User-visible notices** (`systemMessage`, `statusMessage`, `<hook name> hook error`, SessionStart/SubagentStart/PostCompact exit-2 stderr, `continue: false` stopReason) travel in `HookOutcome.notices` and are appended to `state["turn_notices"]` by the nodes that can return state (context node, agent node, tool node, compaction node). `subagent_start`/`subagent_stop`/`session_end`/`notification` notices are logged with `logger.info` only (no state there). `<hook name>` is `HookSpec.name` (`<plugin-seg>:<Event>:<n>`).
16. **Cap (D46)** applies to every hook's context and to each notice (native and code hooks too): over `HooksConfig.max_context_chars_per_hook` (default 10000) the full text goes to `<ZIRO_HOME or ~/.ziro>/sessions/<thread>/hook-output/<hook>-<n>.txt` (`resolve_user_root()` at call time; thread id and hook name sanitized with `re.sub(r"[^A-Za-z0-9_.-]", "_", s)`; `n` = 1 + the count of existing `<hook>-*.txt`) and the text becomes `"[hook output truncated; full text: <path as posix>]\n" + text[:2000]`. A failed write keeps only the 2,000-char head plus `"[hook output truncated]"`.
17. **SessionStart source (D75 as amended by D96).** `compact` when the turn-start context run follows a compaction (`TurnContext.reset`: a turn-entry compaction, or a `/compact` since the last turn); else, when the thread has no AI message, `clear` if `turn.config["configurable"].get("session_start_source") == "clear"` (set by `/clear`, Task 19b) and `startup` otherwise (`/thread new`, `/new`, Ctrl+N stay `startup`); else `resume` when this provider instance has not fired for the thread yet. A mid-turn compaction fires `post_compact` only. Task 10 implements `startup`/`resume`/`compact`; Task 19b adds the `clear` branch. The provider keeps per-thread session text in memory (`ponytail:` unbounded dict keyed by thread id, tiny per entry).
18. **D47 versioning.** One snapshot for key `hooks`: `text` = session text and per-turn text joined by a blank line; `ids = (sha1(session text),)`; `version = f"{ids[0]}:{turn_index}"` when there is per-turn text, else `f"{ids[0]}:"` (`turn_index` = count of non-synthetic human messages). `HooksSnapshot(ContextSnapshot)` adds `turn_text` and overrides `diff`: previous `None` or different `ids` gives the full text; else `turn_text or None`. Section heading `Hook context` (`SECTION_TITLES["hooks"]`).
19. **Context node changes** (needed by the provider): `TurnContext` gains defaulted `messages: tuple[BaseMessage, ...] = ()`, `reset: bool = False`, `notices: list[str] = field(default_factory=list)`; a provider may carry `timeout_s: float | None` (the node uses `getattr(provider, "timeout_s", PROVIDER_TIMEOUT_S)`; `HooksContextProvider.timeout_s = None` because hooks bound themselves, D49); `ziro.context.types.TurnBlocked(Exception)` with `.reason`; a provider raising it makes the node return only `{"messages": [AIMessage("Prompt blocked by hook: <reason>", additional_kwargs={"ziro_hook_block": True})]}` (plus notices), pins untouched, and the new conditional edge `context -> END` fires. Refusal reason fallback: `no reason given`.
20. **Stop continuation.** `agent_node` appends `HumanMessage(<reason>[ + "\n\n" + context], additional_kwargs={"ziro_stop_continue": True})` after the final reply when `post_turn` returns `deny`; the router sends that to `agent`. `ziro_stop_continue` joins `_SYNTHETIC_HUMAN_TAGS`. `stop_hook_active` is true when such a message exists after the last real human message. The main agent caps continuations at `MAX_STOP_CONTINUATIONS = 10` per turn (amended in the Task 12 review: a plugin must not hold a turn open to the recursion limit; the count is derived from the tagged messages in state, compaction keeps the current turn's tagged messages so the cap holds, and each continuation's reason plus context is capped at 4,000 chars; a ralph-loop style plugin that needs more loops past 10 is a known follow-up). `subagent_stop` continuations are capped at `MAX_SUBAGENT_STOP_CONTINUATIONS = 10` per child run because each child `ainvoke` gets a fresh step budget.
21. **Stdin (D51) details.** `hook_event_name` is `PostToolUseFailure` for a failed `post_tool`; `permission_mode` maps `passthrough`/`confirm` to `default`, `readonly` to `plan`, `auto` to `acceptEdits` (absent mode: `default`); `effort` from `configurable["reasoning_effort"]` (TurnRunner and child configs now set it when known); inside a subagent (`subagent_depth > 0`) `agent_id` = child thread id and `agent_type` = child agent id; for `subagent_start`/`subagent_stop` `agent_id` = run id and `agent_type` = agent id; post tools add `tool_response` (success) or `error` (failure) text; `pre_compact`/`post_compact` add `trigger`: `"auto"` for the graph's own compaction, `"manual"` for `/compact` (D96; Task 13 emits `auto`, Task 19b adds `manual`); `session_end` adds `reason`: `"clear"` for `/clear`, `"other"` for every other session end including teardown (D96, D104; CC's `logout` and `prompt_input_exit` have no Ziro equivalent); `transcript_path`, `prompt_id` and `scratchpad_dir` are omitted, never sent empty (D51; D89 records the transcript gap: Ziro writes no CC transcript file, and the plugins on the dev machine that mention `transcript_path` are `hookify`, `plugin-dev`, `ralph-loop`, `remember`, `skill-creator`, `customaize-agent`, `reflexion`, `langfuse-observability`; a design is a future brainstorm, not this run; Task 4 pins the omission with `assert "transcript_path" not in d`); `notification` adds `message` and `notification_type` (`permission_prompt` for `tool_permission` and `plan_approval`, `elicitation_dialog` for `ask_user_question`, `handoff`, `validation`); session start adds `source`; pre turn adds `prompt`.
22. **Tool names for matching (D43).** Local tools: `ziro_to_cc(qualified_name)`; MCP tools (`ToolRegistry.source_of == "mcp"`): qualified `<server>:<tool>` gives `mcp__<server>__<tool>`, a plugin server `<plugin>:<server>:<tool>` gives `mcp__plugin_<plugin>_<server>__<tool>`. No CC name: the stdin keeps the Ziro qualified name and only `*`, empty or absent matchers match. Failure vs success: `post_tool` hooks from `PostToolUse` match only `tool_error is False` and a result whose `status` is not `"error"`; from `PostToolUseFailure` only the reverse. Native `post_tool` hooks never see the new exception-branch event (`tool_error=True`), so their behavior is unchanged.
23. **`if` rule (D49).** `^\s*([A-Za-z0-9_]+)\s*(?:\((.*)\))?\s*$`; tool part must equal the CC tool name; the glob part matches the primary argument with `fnmatch.fnmatchcase`. Primary argument = first string among `command`, `file_path`, `path`, `pattern`, `url`, `query`, `notebook_path` in the CC `tool_input`, else the first string value, else `""`. On non-tool events the rule is ignored.
24. **Loops for async callables.** `HookRunner.arun` (used by every async call site) hops the chain onto a worker thread with `asyncio.to_thread` and remembers the calling loop (`HookRunner._last_loop`); the sync `run` (agent node and compaction node run in LangGraph's executor thread, verified: a sync node runs off the loop thread with no running loop) reuses `_last_loop`. An `mcp_tool` handler submits its coroutine to that loop with `run_coroutine_threadsafe(...).result(timeout)`; when there is no loop, or the caller is on that loop (`session_end`, `notification`), it fails as a non-blocking error (`mcp_tool hooks need an async call site`). Async code hook `fn`s run on a private loop in a worker thread (`ziro.hooks.events.run_coro_blocking`), bounded by `Hook.timeout_s`; they have no host-loop affinity, so they never deadlock (this replaces the fix list's "awaited on the host loop" wording, which spec 6.5 does not state for code hooks). Async subscribers run on the loop that was running at `subscribe()`, else on a private loop; a deciding async subscriber whose loop is the loop driving the turns is refused at subscribe time (`RuntimeError`) and again by `EventChannel.bind_turn_loop` (called by `Agent._aopen`), and at call time a deciding subscriber whose loop is the current thread's running loop falls back to its `on_error`.
25. **Channel transport.** `configurable["event_channel"]` (set by `TurnRunner._build_config` when the runner has one, copied into child configs by `run_subagent` with `parent_thread_id`) and `HookContext.channel` (excluded from dumps). `Agent` owns one `EventChannel`, passes it to `TurnRunner(events=...)`, and `_bound_configurable` adds it for `Agent.graph`/`as_runnable`. The TUI, REPL, `-p` and queue jobs carry no channel (publication skipped there). `Hook`, `HookEvent`, `HookDecision`, `LifecycleEvent`, `EventChannel` are imported from `ziro.hooks` (the pinned `ziro.__all__`, `tests/test_sdk_surface.py`, is not widened).
26. **Code hooks reach `build_graph`** through `AgentSpec.code_hooks: tuple[Hook, ...] = ()` and `SpecProfile.code_hooks`; `create_agent(hooks=[...])` splits `Hook` from `HookSpec`. Code hook matcher: `fnmatch` over the qualified tool name (else the raw name) on tool events; ignored on other events.
27. **One runner per top-level session.** `ziro.graph.graph.build_hook_runner(profile, *, headless, top_level)` builds it (native hooks + `_fold_plugin_hooks` when `top_level` + code hooks when `top_level`); `build_graph(..., hook_runner=None)` uses a passed runner or builds one; `TurnRunner._wire_graph` builds it once, passes it to `SpawnContext(runner=)` and `build_graph(hook_runner=)`, and keeps it as `self._hook_runner` for `_fire_session_end` (which falls back to today's hooks.yaml-only runner when the attribute is absent, keeping its exact `config` dict). The rich REPL (`ChatSession`) and `WorkerPool` are not changed.
28. **Skill hooks (D35).** Registered for a thread by the top-level runner, through module-level stores in `ziro/hooks/registry.py` (survive a `/model` rebuild): on the first successful `load_skill_ref` of a plugin skill in that thread (tool node, after the tool returns) and on a turn whose last real human message carries `additional_kwargs["ziro_plugin_command"]` naming a plugin skill (the tag PR 2 sets in `ziro_cli/commands/prompt_macros.py::make_invocable_command` and `ziro_cli/commands/macro_runner.py::finish_pending_macro`, checked by the `hooks` provider). Hooks come from the skill component's `payload["hooks"]` (PR 2), each handler through the same `_cc_hook_spec` builder as plugin hooks, only for an active (thread) and trusted plugin, never headless. `once: true` removes the hook after its first run whose decision is not `failed`; a skill registers once per thread (re-running it does not re-add a removed `once` hook).
29. **`continue: false`** maps to `interrupt` with `stopReason` (also a notice): it blocks a turn on `pre_turn`, degrades to a notice on `pre_tool`, and is dropped by `HONORED_VERBS` elsewhere. **`onFailure: "block"`** turns a failure (non-zero exit other than 2, timeout, spawn or connection error) into `deny` on `pre_tool`, `pre_turn` and `pre_compact`; elsewhere a failure is the non-blocking `<hook name> hook error` notice.
30. **`prompt` handler** sends `prompt` with `$ARGUMENTS` replaced by the stdin JSON to the fast tier (temperature 0, max 512 tokens) through `ziro.hooks.cc._prompt_llm(provider)`; it reads the first `{...}` JSON object in the reply: `{"ok": false, "reason": r}` becomes `decision: "block"` with `r`, `{"ok": true}` becomes `{}`, anything else is read with the D44 output schema; no JSON is a non-blocking error. **`http` handler** posts through `ziro.hooks.cc._http_post(url, *, body, headers, timeout) -> tuple[int, str]` (httpx, no redirects); `$VAR`/`${VAR}` in header values expand only for names in `allowedEnvVars` (others stay literal). **`mcp_tool` handler** resolves `server` `plugin:<plugin>:<server>` to Ziro server `<plugin>:<server>` (any other value is a Ziro server name) and the tool `<server>:<tool>` through `HookRunner.tool_lookup` (set by `build_graph` from the live registry); string values in `input` expand `${tool_input.<dotted.path>}` from the stdin `tool_input`; a raised exception (the adapter's `isError`) is a non-blocking error.
31. **Acceptance** runs outside pytest on the server's real install (read-only): the scan before/after and the Task 20 inventory script, recorded in the PR body.
32. **D78 seams (13.8).** The 11 added events fire at the symbols of the call-site table above (Tasks 15 to 19). Findings from the code that shape them: the main agent has no provider failover (only `run_subagent` candidate lists), so `PostModelSwitch` `auto` fires only there and `StopFailure` fires after the adapter retries and the returned-failure loop; Ziro reads AGENTS.md only from the workspace root, so `InstructionsLoaded.memory_type` is always `Project`; todo items have no description, so `task_description` is omitted; the `tasks:` tools are sync and config-free, so the task events fire at the tool node around their `Command`; `UserPromptExpansion` fires in the `hooks` provider from PR 2's `ziro_plugin_command` tag so TUI, REPL and `-p` share one fire point. Setup `maintenance` is fired by PR 5 after `ziro plugin update <id>` through `ziro.hooks.setup.fire_setup(plugin_id, "maintenance")` (Task 17 provides it; PR 3 itself never calls it with `maintenance`).
33. **`/clear` and `/compact` (D96, amends D75).** Seams found in the code: the builtin registry `ziro_cli/commands/builtins.py::register_builtins`, `ziro_cli/commands/registry.py::RETIRED_COMMANDS` (its `"clear"` entry is removed; `theme` and `flavour` stay, PR 6 owns `theme`), the TUI intercept in `ZiroTUI._handle_command` (beside `name == "new"`), the fresh-thread paths `TurnRunner.new_thread` / `ChatSession.clear_thread` / `ZiroTUI._start_new_thread`, the graph's compaction node `make_compaction_node.compaction_node` (wired at `build_graph` as node `"compaction"`), and the summarizer `ziro/compaction/summarizer.py::make_summarizer`. Design:
    - `/clear` (TUI and REPL, `interactive_only=True`, category `session`): `fire_session_end(..., reason="clear")` for the old thread first, then the existing fresh-thread path, then `configurable["session_start_source"] = "clear"` on the new thread's config, so the new thread's first turn fires `SessionStart` with source `clear` (Decision 17). `/thread new`, `/new` and Ctrl+N keep working unchanged (no SessionEnd, source `startup`). The TUI clears the transcript exactly like `/new` and announces `Started a fresh conversation`.
    - `/compact [instructions]` (TUI and REPL, category `session`, not safe while busy): compaction runs now through the real graph so the memory drop handler (`memory/extract.py::wrap_compaction`) and the hooks see it, without a model call. `ziro.compaction.node.run_manual_compaction(graph, config, *, enabled, instructions="") -> list[str]` invokes the graph with input `{"messages": [], "turn_notices": []}` and a config copy carrying `configurable["compact_manual"] = {"instructions": instructions}`. `build_graph` (only when the compaction node exists) routes `START` with `_route_start(state, config: RunnableConfig)` (annotated exactly `RunnableConfig`) to `"compaction"` when `compact_manual` is present, else to today's first node, and routes `"compaction"` with `_route_after_compaction(state, config: RunnableConfig)` to `END` when `compact_manual` is present, else `"context"`. No state key is added, so nothing persists into the thread. In `compaction_node`, `compact_manual` skips the trigger check, uses `pick_split(msgs, cfg, 0, model, pinned=-1)` (drop as much as `keep_recent_min` allows, on a clean boundary), fires `pre_compact`/`post_compact` with `trigger: "manual"`, calls `summarizer(summary, to_drop, instructions)` when instructions are non-empty (else the two-argument call), and appends the notice `Compacted <n> messages.`; nothing droppable (empty thread, a pending tool call, `split == 0`) gives only the notice `Nothing to compact.`. The summarizer prompt gains, when instructions are given, the line `The user asked the summary to focus on: <instructions>` right before `Return the updated summary only.`; `SummarizeFn` becomes a `Protocol` whose `__call__(existing_summary: str, dropped: Sequence[BaseMessage], instructions: str = "") -> str` keeps two-argument test doubles valid. `enabled=False` (the agent's `compaction_policy.yaml` has `enabled: false`, so the graph has no compaction node) returns `["Compaction is off for this agent (compaction_policy.yaml enabled: false)."]` without invoking. The next turn's context run sees `context_reset` and fires `SessionStart` with source `compact`, as after an automatic compaction.
34. **Transcript gap (D89).** Documentation only: Decision 21's omission list, the PR body's manual follow-ups and the AGENTS.md hooks paragraph name the gap and the eight affected plugins. No code.
35. **Opt-in parallel for Ziro's own hooks (D100, D50 follow-up).** `HookSpec.parallel: bool = Field(False, description="Run this hook at the same time as the event's other parallel hooks. Results merge: any deny wins, the last modify in declaration order wins, contexts concatenate.")` and `Hook.parallel: bool = False`. Grouping is per chain segment (the code-hook segment and the native segment; D30 order between segments is unchanged): `ziro.hooks.runner.parallel_plan(items: Sequence[T], is_parallel: Callable[[T], bool]) -> list[list[T]]` keeps every unmarked item as a one-element step in declaration order and puts all marked items of the segment, in declaration order, into one step at the position of the first marked item (a one-element step behaves exactly like a sequential hook). A multi-element step submits every hook to `_CC_POOL` with the same input context, waits for all, passes each decision through `_honor` and `cap_hook_text`, and merges with `ziro.hooks.runner.merge_parallel(decisions: Sequence[HookDecision]) -> HookDecision`: the first `deny` in declaration order (its reason) wins; else the first `interrupt`; else, when any hook returned `modify`, `verb="modify"` with the payload of the LAST `modify` in declaration order only (earlier modifies of the group are not folded); else `allow`; `context` is the non-empty contexts joined with `"\n\n"` in declaration order, `notices` concatenated, `failed` true when any was. The merged decision then enters the chain exactly like one hook's decision: `deny`/`interrupt` stop the chain (no later step, segment or Claude Code group runs), `modify` is applied with `ctx.apply` once, and later sequential hooks see the result. Unmarked hooks keep today's chain: each `modify` folds before the next hook runs and the first deny stops. `decided_by` stays `code` or `native`. The Claude Code group (Decision 10) is unchanged. `HookSpec` is a config model (`hooks` section, `HooksConfig`), so the task regenerates the schemas.

## Review Focus

1. A plugin hook's `allow` (any form) never passes a Ziro deny, and a `permission_request` approval never answers a destructive-git ask. Tests: Task 11 `test_permission_request_allow_skips_prompt_but_not_policy_deny`, `test_permission_request_cannot_approve_destructive_git`.
2. Untrusted, strict or headless: no plugin hook or skill hook runs. Tests: Task 9 `test_untrusted_and_headless_hooks_stay_inert`, Task 14 `test_skill_hooks_inert_when_untrusted`.
3. Nothing is written to stdout or stderr from hook execution on any thread. Tests: Task 4 `test_command_hook_output_never_printed`, Task 10 `test_hooks_provider_writes_nothing_to_stdio`.
4. Observers never block a turn and drops are counted; a deciding subscriber cannot deadlock the turn loop. Tests: Task 7.
5. A `UserPromptSubmit` block ends the turn before any model call; a Stop block continues and `memory_post` runs once, at the real end. Tests: Task 10 `test_pre_turn_block_ends_turn_without_model_call`, Task 12 `test_stop_block_continues_and_memory_post_runs_once`.
6. `session_start` and `pre_turn` fire exactly once per turn after the move. Test: Task 10 `test_session_start_and_pre_turn_fire_once`.
7. `/compact` never calls the main model and leaves no state behind that reroutes a later turn; `/clear` fires `SessionEnd` for the old thread before the new one exists. Tests: Task 19b `test_compact_routes_start_to_compaction_to_end_without_model_call`, `test_clear_conversation_fires_session_end_then_new_thread`.
8. Hooks without `parallel` behave exactly as before (sequential `modify` folding, first deny stops the chain); a `parallel` group's deny always wins and stops every later hook, and only its last `modify` applies. Tests: Task 8a `test_unmarked_hooks_keep_sequential_folding_and_first_deny`, `test_parallel_group_any_deny_wins_and_stops_chain`, `test_parallel_group_last_modify_wins_not_folded`.

---

### Task 1: Hook model surface, `HONORED_VERBS`, `hook_context`, cap knob

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/models.py`, `apps/web/public/schemas/v1/*.schema.json` (regenerated)
- Test: `tests/test_hooks_models_pr3.py` (new)

**Interfaces:**
- Produces (`ziro.hooks.models`):
  - `HookEvent` gains `subagent_start = "subagent_start"`, `post_compact = "post_compact"`, `permission_request = "permission_request"` and the 11 D78 members `setup = "setup"`, `prompt_expansion = "prompt_expansion"`, `permission_denied = "permission_denied"`, `post_tool_batch = "post_tool_batch"`, `message_display = "message_display"`, `task_created = "task_created"`, `task_completed = "task_completed"`, `stop_failure = "stop_failure"`, `instructions_loaded = "instructions_loaded"`, `pre_model_switch = "pre_model_switch"`, `post_model_switch = "post_model_switch"`. `TOOL_EVENTS = {pre_tool, post_tool, permission_request, permission_denied}`.
  - `HonoredVerb = Literal["allow", "deny", "modify", "interrupt", "context"]`; `HONORED_VERBS: dict[HookEvent, frozenset[HonoredVerb]]` exactly as Decision 11; `NOTIFY_ONLY: frozenset[HookEvent]` = events whose set is `{"allow"}`.
  - `HookDecision` gains `context: str = ""`, `notices: list[str] = Field(default_factory=list)`, `failed: bool = False`.
  - `HookOutcome` gains `context_text: str = ""`, `notices: list[str] = Field(default_factory=list)`, `decided_by: str = ""`.
  - `HookContext` gains `qualified_name: str | None = None`, `tool_source: str | None = None`, `tool_error: bool = False`, `tool_use_id: str | None = None`, `event_data: dict[str, object] = Field(default_factory=dict)`, `channel: object | None = Field(default=None, exclude=True)`, `runtime: dict[str, object] = Field(default_factory=dict, exclude=True)`. `apply()` becomes `self.model_copy(update=...)` with the same merge rules (keeps `channel`/`runtime`).
  - `HooksConfig.max_context_chars_per_hook: int = Field(10000, ge=1, description="Characters kept per hook output field before the full text moves to a file.")`.
  - `def hook_context(event: HookEvent, config: Mapping[str, object] | None, *, state: Mapping[str, object] | None = None, modes_config: "ModesConfig | None" = None, tool_name: str | None = None, qualified_name: str | None = None, tool_source: str | None = None, tool_args: dict[str, object] | None = None, tool_result: object = None, tool_error: bool = False, tool_use_id: str | None = None, event_data: Mapping[str, object] | None = None) -> HookContext`. `config` is a run config (`{"configurable": {...}}`). `HookContext.config` = `{"user_id", "agent_id", "thread_id"}` (values may be `None`, as today) plus `workspace` and `subagent_depth` only when truthy. `runtime` = `{"provider", "reasoning_effort", "parent_thread_id"}` from configurable plus `"permission_mode": resolve_spec(config, modes_config).preset` when `modes_config` is given (lazy import of `ziro.permissions.mode.resolve_spec`). `channel` = `configurable.get("event_channel")`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_models_pr3.py
import pytest

from ziro.hooks.models import (
    HONORED_VERBS, NOTIFY_ONLY, TOOL_EVENTS, HookContext, HookDecision, HookEvent,
    HookOutcome, HooksConfig, hook_context,
)


def test_new_events_and_tool_events():
    assert {e.value for e in HookEvent} >= {"subagent_start", "post_compact", "permission_request"}
    assert {e.value for e in HookEvent} >= {
        "setup", "prompt_expansion", "permission_denied", "post_tool_batch", "message_display", "task_created",
        "task_completed", "stop_failure", "instructions_loaded", "pre_model_switch", "post_model_switch"}
    assert HookEvent.permission_request in TOOL_EVENTS and HookEvent.permission_denied in TOOL_EVENTS


def test_honored_matrix_is_total_and_exact():
    assert set(HONORED_VERBS) == set(HookEvent)
    assert HONORED_VERBS[HookEvent.pre_turn] == {"allow", "deny", "interrupt", "context"}
    assert HONORED_VERBS[HookEvent.post_tool] == {"allow", "modify", "context"}
    assert HONORED_VERBS[HookEvent.permission_request] == {"allow", "deny", "modify"}
    assert NOTIFY_ONLY == {HookEvent.pre_model, HookEvent.post_model, HookEvent.post_compact,
                           HookEvent.notification, HookEvent.session_end, HookEvent.setup,
                           HookEvent.stop_failure, HookEvent.instructions_loaded}
    assert HONORED_VERBS[HookEvent.post_tool_batch] == {"allow", "deny", "interrupt", "context"}
    assert HONORED_VERBS[HookEvent.message_display] == {"allow", "modify"}
    assert HONORED_VERBS[HookEvent.pre_model_switch] == {"allow", "deny", "interrupt"}
    assert HONORED_VERBS[HookEvent.task_completed] == {"allow", "deny"}


def test_decision_and_outcome_defaults_keep_native_shape():
    d = HookDecision()
    assert (d.verb, d.context, d.notices, d.failed) == ("allow", "", [], False)
    o = HookOutcome()
    assert (o.context_text, o.notices, o.decided_by) == ("", [], "")


def test_hook_context_helper_picks_identity_and_runtime():
    sentinel = object()
    cfg = {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a", "provider": "openrouter",
                            "workspace": "/w", "event_channel": sentinel, "reasoning_effort": "high"}}
    ctx = hook_context(HookEvent.pre_turn, cfg, event_data={"prompt": "hi"})
    assert ctx.config == {"user_id": "u", "agent_id": "a", "thread_id": "t", "workspace": "/w"}
    assert ctx.channel is sentinel and ctx.runtime["provider"] == "openrouter"
    assert ctx.runtime["reasoning_effort"] == "high" and ctx.event_data == {"prompt": "hi"}
    assert "channel" not in ctx.model_dump() and "runtime" not in ctx.model_dump()


def test_hook_context_without_extras_matches_todays_subset():
    ctx = hook_context(HookEvent.subagent_stop, {"configurable": {"thread_id": "t1", "user_id": "u1",
                                                                 "agent_id": "parent", "provider": "x"}})
    assert ctx.config == {"user_id": "u1", "agent_id": "parent", "thread_id": "t1"}


def test_apply_keeps_excluded_fields():
    ch = object()
    ctx = HookContext(event=HookEvent.pre_tool, state={}, config={}, tool_args={"a": 1}, channel=ch)
    new = ctx.apply(HookDecision(verb="modify", payload={"tool_args": {"b": 2}}))
    assert new.tool_args == {"a": 1, "b": 2} and new.channel is ch


def test_cap_knob_default_and_validation():
    assert HooksConfig().max_context_chars_per_hook == 10000
    with pytest.raises(ValueError):
        HooksConfig(max_context_chars_per_hook=0)
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_models_pr3.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'HONORED_VERBS'`.
- [x] **Step 3: Implement** the interfaces above. Then `uv run ziro schema --write` (the `HookEvent` enum and the new `HooksConfig` field change the `hooks` schema; `HookSpec.cc` arrives in Task 2 and is schema-hidden).
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_models_pr3.py tests/test_hooks.py tests/test_config_schemas.py -q -p no:cacheprovider` and `uv run ziro schema --check`. Expected: PASS, exit 0. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): new events, honored-verb matrix, hook_context helper, context cap knob` with the regenerated schemas (trailer).

### Task 2: `ziro.hooks.cc` matching, handler model, import notes

**Files:**
- Create: `packages/ziro-core/src/ziro/hooks/cc.py`
- Modify: `packages/ziro-core/src/ziro/hooks/models.py` (`HookSpec.cc`)
- Test: `tests/test_hooks_cc_match.py` (new)

**Interfaces:**
- Consumes: `ziro.plugins.tool_map.ziro_to_cc`, `cc_tool_input` (PR 2), lazily.
- Produces (`ziro.hooks.cc`):
  - `CC_EVENT_MAP: dict[str, HookEvent]` = the 24 rows of D42 and D78 (`PostToolUse` and `PostToolUseFailure` both to `post_tool`; `Setup` to `setup`, `UserPromptExpansion` to `prompt_expansion`, `PermissionDenied` to `permission_denied`, `PostToolBatch` to `post_tool_batch`, `MessageDisplay` to `message_display`, `TaskCreated` to `task_created`, `TaskCompleted` to `task_completed`, `StopFailure` to `stop_failure`, `InstructionsLoaded` to `instructions_loaded`, `PreModelSwitch` to `pre_model_switch`, `PostModelSwitch` to `post_model_switch`).
  - `CC_HANDLER_TYPES: dict[str, frozenset[str]]`, the D79 matrix: all four types (`command`, `http`, `mcp_tool`, `prompt`) on `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PostToolBatch`, `PermissionDenied`, `Stop`, `SubagentStop`, `TaskCreated`, `TaskCompleted`, `UserPromptSubmit`, `UserPromptExpansion`, `PermissionRequest`; `command`, `http`, `mcp_tool` on `Notification`, `PreCompact`, `PostCompact`, `PreModelSwitch`, `PostModelSwitch`, `SessionEnd`, `StopFailure`, `SubagentStart`, `InstructionsLoaded`, `MessageDisplay`; `command`, `mcp_tool` on `SessionStart`; `command` on `Setup`. Its keys equal `CC_EVENT_MAP`'s. `cc_event_name(ctx: HookContext) -> str` (`PostToolUseFailure` when `ctx.event is post_tool and is_tool_failure(ctx)`).
  - `is_tool_failure(ctx) -> bool`: `ctx.tool_error or getattr(ctx.tool_result, "status", None) == "error"`.
  - `match_cc_matcher(matcher: str | None, value: str) -> bool`: `None`, `""`, `"*"` match all; `re.fullmatch(r"[A-Za-z0-9_\- ,|]*", matcher)` means exact name or `|`/`,` list (parts stripped); else `re.search(matcher, value)`, an invalid regex matches nothing.
  - `cc_tool_name(name: str | None, source: str | None = None) -> str | None` (Decision 22).
  - `primary_argument(tool_input: Mapping[str, object]) -> str`; `parse_if_rule(rule: str) -> tuple[str, str | None] | None`; `if_rule_matches(rule: str, cc_name: str, tool_input: Mapping[str, object]) -> bool` (Decision 23; empty rule is `True`).
  - `class CcHandler(BaseModel)` (`extra="ignore"`): `cc_event: str`, `hook_type: Literal["command", "http", "mcp_tool", "prompt"] = "command"`, `command: str = ""`, `args: list[str] | None = None`, `shell: Literal["bash", "powershell"] | None = None`, `timeout: float | None = None`, `run_async: bool = False`, `on_failure: Literal["continue", "block"] = "continue"`, `status_message: str = ""`, `once: bool = False`, `if_rule: str = ""`, `url: str = ""`, `headers: dict[str, str] = {}`, `allowed_env_vars: list[str] = []`, `server: str = ""`, `tool: str = ""`, `input: dict[str, object] = {}`, `prompt: str = ""`, `plugin_root: str = ""`.
  - `cc_handler(event: str, raw: Mapping[str, object], *, plugin_root: str) -> CcHandler | None`: maps CC keys (`type`, `async`/`asyncRewake` to `run_async`, `onFailure`, `statusMessage`, `once`, `if`, `allowedEnvVars`, others by name); `None` when the event is unmapped, the type is not one of the four, the type is not in `CC_HANDLER_TYPES[event]`, the `if` rule does not parse, or the type's required field is empty (`command`, `url`, `server`+`tool`, `prompt`). An invalid `shell` value becomes `None`.
  - `effective_timeout(h: CcHandler) -> float` (Decision 8).
  - `cc_hook_import_notes(event: str, raw: Mapping[str, object]) -> list[str]` (Decision 4 wording); `cc_hook_grants(raw: Mapping[str, object]) -> list[Grant]` (`http`: `network` with the url, header names and `allowedEnvVars`; else `shell_exec` with the full exec argv (`shlex.join([command, *args])`), `server:tool` for `mcp_tool`, or the prompt; each capped at 300 chars with a `...(+N chars)` marker, not the first 60 chars; `network` joins `DANGEROUS_GRANT_KINDS`, so an http-only plugin needs trust). `Grant` imported lazily from `ziro.plugins.models`.
  - `cc_hook_matches(spec: HookSpec, ctx: HookContext) -> bool`: tool events (`pre_tool`, `post_tool`, `permission_request`, `permission_denied`) by CC name (Decisions 22, 23, failure split), `session_start` on `event_data["source"]` (default `startup`), compaction on `event_data["trigger"]` (default `auto`), subagent events on `ctx.tool_name`, `notification` on `event_data["notification_type"]`; D78 targets: `setup` on `event_data["trigger"]`, `prompt_expansion` on `event_data["command_name"]`, `stop_failure` on `event_data["error"]`, `instructions_loaded` on `event_data["load_reason"]`, `pre_model_switch` and `post_model_switch` on `event_data["to_model"]` with a trailing `[...]` removed (`re.sub(r"\[[^\]]*\]$", "", v)`); `post_tool_batch`, `message_display`, `task_created`, `task_completed` and every other event ignore the matcher (`True`).
- `ziro.hooks.models.HookSpec` gains `cc: SkipJsonSchema[CcHandler | None] = None` (import `CcHandler` under `TYPE_CHECKING` is not enough for pydantic: define `CcHandler` in `ziro/hooks/models.py` and re-export it from `ziro.hooks.cc`, which avoids an import cycle).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_cc_match.py
import pytest

from ziro.hooks.cc import (
    CC_EVENT_MAP, cc_handler, cc_hook_import_notes, cc_hook_matches, cc_tool_name,
    effective_timeout, if_rule_matches, match_cc_matcher,
)
from ziro.hooks.models import HookContext, HookEvent, HookSpec


def test_event_map_rows():
    assert CC_EVENT_MAP["PostToolUseFailure"] is HookEvent.post_tool
    assert CC_EVENT_MAP["PermissionRequest"] is HookEvent.permission_request
    assert CC_EVENT_MAP["Setup"] is HookEvent.setup and CC_EVENT_MAP["PostModelSwitch"] is HookEvent.post_model_switch
    assert "TeammateIdle" not in CC_EVENT_MAP and len(CC_EVENT_MAP) == 24


def test_handler_type_matrix_d79():
    from ziro.hooks.cc import CC_HANDLER_TYPES

    assert set(CC_HANDLER_TYPES) == set(CC_EVENT_MAP)
    assert CC_HANDLER_TYPES["Setup"] == {"command"} and CC_HANDLER_TYPES["SessionStart"] == {"command", "mcp_tool"}
    assert "prompt" not in CC_HANDLER_TYPES["MessageDisplay"] and "prompt" in CC_HANDLER_TYPES["TaskCreated"]
    assert cc_handler("SessionStart", {"type": "prompt", "prompt": "p"}, plugin_root="") is None
    assert cc_handler("Setup", {"type": "http", "url": "https://h"}, plugin_root="") is None
    assert cc_handler("Setup", {"command": "x"}, plugin_root="") is not None


@pytest.mark.parametrize("matcher,value,ok", [
    (None, "Bash", True), ("", "Bash", True), ("*", "x", True),
    ("Bash", "Bash", True), ("Bash", "BashX", False),
    ("Edit|Write|MultiEdit", "Write", True), ("Edit, Write", "Write", True),
    ("startup|resume", "compact", False),
    ("Read|^Bash$|^mcp__.+__memory_search$", "mcp__srv__memory_search", True),
    ("^Bash$", "Bash2", False), ("(", "x", False),
])
def test_matcher_semantics(matcher, value, ok):
    assert match_cc_matcher(matcher, value) is ok


def test_mcp_and_plugin_mcp_names():
    assert cc_tool_name("github:create_issue", "mcp") == "mcp__github__create_issue"
    assert cc_tool_name("caveman:mem:search", "mcp") == "mcp__plugin_caveman_mem__search"
    assert cc_tool_name("shell:run_shell", "local") == "Bash"


def test_if_rule():
    assert if_rule_matches("Bash(git*commit*)", "Bash", {"command": "git commit -m x"})
    assert not if_rule_matches("Bash(git*push*)", "Bash", {"command": "git commit"})
    assert if_rule_matches("Bash", "Bash", {"command": "ls"})
    assert not if_rule_matches("Read", "Bash", {"command": "ls"})


def test_handler_parse_and_defaults():
    h = cc_handler("PreToolUse", {"type": "command", "command": "node", "args": ["a.js"],
                                  "async": True, "statusMessage": "s", "onFailure": "block"}, plugin_root="/p")
    assert (h.args, h.run_async, h.status_message, h.on_failure, h.plugin_root) == (["a.js"], True, "s", "block", "/p")
    assert effective_timeout(h) == 600
    assert effective_timeout(cc_handler("UserPromptSubmit", {"command": "x"}, plugin_root="")) == 30
    assert effective_timeout(cc_handler("Stop", {"type": "prompt", "prompt": "p"}, plugin_root="")) == 30
    assert effective_timeout(cc_handler("MessageDisplay", {"command": "x"}, plugin_root="")) == 10
    assert cc_handler("TeammateIdle", {"command": "x"}, plugin_root="") is None
    assert cc_handler("Stop", {"type": "agent", "prompt": "p"}, plugin_root="") is None
    assert cc_handler("Stop", {"command": "x", "if": "Bash(a"}, plugin_root="") is None
    assert cc_handler("Stop", {"command": "x", "asyncRewake": True}, plugin_root="").run_async is True


def test_import_notes_wording():
    assert cc_hook_import_notes("TeammateIdle", {"command": "x"}) == ["hook event TeammateIdle is not supported in Ziro"]
    assert cc_hook_import_notes("Stop", {"type": "agent"}) == [
        "agent hooks are not run in Ziro; use a prompt hook for a model decision"]
    assert cc_hook_import_notes("SessionStart", {"type": "prompt", "prompt": "p"}) == [
        "prompt hooks are not supported on SessionStart"]
    assert cc_hook_import_notes("Setup", {"command": "echo $CLAUDE_ENV_FILE"}) == [
        "CLAUDE_ENV_FILE is not provided to Setup hooks in Ziro"]
    assert cc_hook_import_notes("Stop", {"command": "x", "asyncRewake": True}) == [
        "asyncRewake is not supported in Ziro; the hook runs as async"]
    assert cc_hook_import_notes("PostToolUse", {"command": "x", "if": "Bash(a"}) == [
        'hook "if" rule Bash(a is not supported in Ziro; the hook is skipped']
    assert cc_hook_import_notes("Stop", {"command": "x", "commandWindows": "y"}) == []


def _spec(event, cc_event, matcher="*"):
    return HookSpec(name="p:x:0", event=event, matcher=matcher, plugin_id="cc/p",
                    cc=cc_handler(cc_event, {"command": "x"}, plugin_root="/p"))


def test_post_tool_success_failure_split_and_unknown_tool():
    ok = HookContext(event=HookEvent.post_tool, state={}, config={}, qualified_name="shell:run_shell",
                     tool_source="local", tool_args={"command": "ls"})
    bad = ok.model_copy(update={"tool_error": True})
    assert cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", "Bash"), ok)
    assert not cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", "Bash"), bad)
    assert cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUseFailure"), bad)
    odd = ok.model_copy(update={"qualified_name": "zz:nothing_like_cc"})
    assert not cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", ".*"), odd)
    assert cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", "*"), odd)


def test_session_start_source_matcher():
    ctx = HookContext(event=HookEvent.session_start, state={}, config={}, event_data={"source": "resume"})
    assert cc_hook_matches(_spec(HookEvent.session_start, "SessionStart", "startup|resume"), ctx)
    assert not cc_hook_matches(_spec(HookEvent.session_start, "SessionStart", "startup"), ctx)
```

`zz:nothing_like_cc` relies on PR 2's `ziro_to_cc` returning `None` for an unknown Ziro name (D6: unknown names map to nothing).

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_cc_match.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.hooks.cc'`.
- [x] **Step 3: Implement** the interfaces above. `cc.py` module-level imports: `fnmatch`, `json`, `os`, `re`, `shutil`, `subprocess`, `threading`, `dataclasses`, `pathlib`, `typing`, `ziro.hooks.models`.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_cc_match.py tests/test_hooks.py -q -p no:cacheprovider` and `uv run ziro schema --check`. Expected: PASS, exit 0 (the `cc` field is not in the schema). `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): Claude Code event map, matcher, if rule and handler model` (trailer).

### Task 3: `cc_decision` (D44, D45) and `cap_hook_text` (D46)

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/cc.py`
- Test: `tests/test_hooks_cc_decision.py` (new)

**Interfaces:**
- Consumes: `ziro.plugins.tool_map.ziro_tool_args` (PR 2), lazily.
- Produces:
  - `@dataclass(frozen=True) class CcHookResult: exit_code: int | None; stdout: str = ""; stderr: str = ""; error: str = ""; hook_name: str = ""; cc_tool_name: str | None = None; on_failure: Literal["continue", "block"] = "continue"`.
  - `cc_decision(event: HookEvent, result: CcHookResult) -> HookDecision`, the full table:
    - failure (`exit_code is None` or not in `(0, 2)`): `onFailure: "block"` on `pre_tool`/`pre_turn`/`pre_compact` gives `deny` with `stderr or error or "<hook name> hook error"`; else `allow`, `failed=True`, `notices=["<hook name> hook error"]`.
    - exit 2: `pre_tool`, `pre_turn`, `pre_compact`, `post_turn`, `subagent_stop`: `deny` with `stderr.strip() or "blocked by hook"`; `post_tool`: `allow` with `context=stderr`; `session_start`, `subagent_start`, `session_end`, `post_compact`: `allow` with `notices=[stderr]` (when non-empty); `permission_request`, `notification`, `pre_model`, `post_model`: `allow`.
    - exit 0, stdout not one JSON object: `context = stdout.strip()` on `session_start` and `pre_turn` (D45), else `allow`.
    - exit 0, JSON object `j`: `systemMessage` to notices; `continue: false` gives `interrupt` with `stopReason` (and the stopReason as a notice); `decision: "block"` gives `deny` with `reason` on `pre_tool`, `pre_turn`, `pre_compact`, `post_turn`, `subagent_stop`, and `allow` with `context=reason` on `post_tool`; `hookSpecificOutput` per D44: `pre_tool` `permissionDecision` (`deny` to deny with `permissionDecisionReason`; `ask` to `interrupt` with `payload={"hitl": True}`; `allow`/`defer` no verdict), `updatedInput` to `modify` with `payload={"tool_args": ziro_tool_args(cc_tool_name, updatedInput) if cc_tool_name else dict(updatedInput)}`, `additionalContext` to context; `post_tool` `updatedToolOutput` (string kept, else `json.dumps`) to `modify` `payload={"tool_result": ...}`, `additionalContext` to context; `permission_request` `decision.behavior` (`allow` to `payload={"behavior": "allow"}`, `deny` to `deny` with `decision.message or "denied by hook"`), `decision.updatedInput` to `modify` (payload carries `tool_args` and `behavior`); `session_start`, `subagent_start`, `post_turn`, `subagent_stop`, `pre_turn` `additionalContext` to context. `suppressOutput`, `terminalSequence`, `initialUserMessage`, `watchPaths`, `sessionTitle`, `reloadSkills` ignored. Precedence: `deny` over `interrupt` over `modify` over `allow`; context and notices are kept on every verb.
    - D78 rows (exit 2 and the JSON keys; anything not listed here is ignored for that event): `prompt_expansion`: exit 2 or `decision: "block"` gives `deny` (`reason` or stderr), `hookSpecificOutput.additionalContext` to context. `permission_denied`: `hookSpecificOutput.retry: true` gives `modify` with `payload={"retry": True}`; exit 2 ignored. `post_tool_batch`: exit 2 or `decision: "block"` gives `deny` (`reason` or stderr), `continue: false` gives `interrupt` (`stopReason`), `hookSpecificOutput.additionalContext` to context. `message_display`: `hookSpecificOutput.displayContent` (a string) gives `modify` with `payload={"display_content": <text>}`; exit 2 ignored. `task_created`, `task_completed`: exit 2 or `decision: "block"` gives `deny` (`reason` or stderr); `continue: false` ignored. `pre_model_switch`: exit 2, `decision: "block"` or `hookSpecificOutput.permissionDecision: "deny"` gives `deny` (reason from `reason`, `permissionDecisionReason` or stderr); `permissionDecision: "ask"` gives `interrupt` with `payload={"hitl": True}`; `"allow"` no verdict. `post_model_switch`: plain stdout (D45 extended by D78) and `hookSpecificOutput.additionalContext` to context; exit 2 ignored. `setup`, `stop_failure`, `instructions_loaded`: output and exit code ignored (always plain `allow`, a non-zero exit is not even a notice).
  - `cap_hook_text(text: str, *, hook_name: str, thread_id: str | None, limit: int) -> str` (Decision 16).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_cc_decision.py
import json

from ziro.hooks.cc import CcHookResult, cap_hook_text, cc_decision
from ziro.hooks.models import HookEvent as E


def R(code=0, out="", err="", **kw):
    return CcHookResult(exit_code=code, stdout=out, stderr=err, hook_name="p:Ev:0", **kw)


def test_plain_stdout_context_only_for_session_start_and_prompt():
    assert cc_decision(E.session_start, R(out="hello\n")).context == "hello"
    assert cc_decision(E.pre_turn, R(out="ctx")).context == "ctx"
    assert cc_decision(E.post_turn, R(out="ignored")).context == ""


def test_exit2_by_event():
    assert cc_decision(E.pre_tool, R(2, err="no")).verb == "deny"
    assert cc_decision(E.pre_turn, R(2, err="no")).reason == "no"
    assert cc_decision(E.post_turn, R(2, err="keep going")).verb == "deny"
    d = cc_decision(E.post_tool, R(2, err="lint failed"))
    assert (d.verb, d.context) == ("allow", "lint failed")
    assert cc_decision(E.session_start, R(2, err="warn")).notices == ["warn"]
    assert cc_decision(E.permission_request, R(2, err="x")).verb == "allow"


def test_other_exit_is_nonblocking_error_unless_on_failure_block():
    d = cc_decision(E.pre_tool, R(1, err="boom"))
    assert (d.verb, d.failed, d.notices) == ("allow", True, ["p:Ev:0 hook error"])
    assert cc_decision(E.pre_tool, R(1, err="boom", on_failure="block")).verb == "deny"
    assert cc_decision(E.post_turn, R(None, error="timed out", on_failure="block")).verb == "allow"


def test_json_fields():
    j = lambda o: R(out=json.dumps(o))
    assert cc_decision(E.pre_turn, j({"continue": False, "stopReason": "stop"})).verb == "interrupt"
    d = cc_decision(E.pre_tool, j({"hookSpecificOutput": {"permissionDecision": "ask",
                                                         "permissionDecisionReason": "sure?"}}))
    assert (d.verb, d.payload, d.reason) == ("interrupt", {"hitl": True}, "sure?")
    assert cc_decision(E.pre_tool, j({"hookSpecificOutput": {"permissionDecision": "defer"}})).verb == "allow"
    d = cc_decision(E.post_tool, j({"hookSpecificOutput": {"updatedToolOutput": "NEW", "additionalContext": "c"}}))
    assert (d.verb, d.payload, d.context) == ("modify", {"tool_result": "NEW"}, "c")
    d = cc_decision(E.permission_request, j({"hookSpecificOutput": {"decision": {"behavior": "allow"}}}))
    assert (d.verb, d.payload) == ("allow", {"behavior": "allow"})
    d = cc_decision(E.post_turn, j({"decision": "block", "reason": "tests fail", "systemMessage": "note"}))
    assert (d.verb, d.reason, d.notices) == ("deny", "tests fail", ["note"])
    assert cc_decision(E.post_tool, j({"decision": "block", "reason": "fix it"})).context == "fix it"


def test_d78_rows():
    j = lambda o: R(out=json.dumps(o))
    assert cc_decision(E.prompt_expansion, R(2, err="no")).verb == "deny"
    assert cc_decision(E.prompt_expansion, j({"hookSpecificOutput": {"additionalContext": "c"}})).context == "c"
    d = cc_decision(E.permission_denied, j({"hookSpecificOutput": {"retry": True}}))
    assert (d.verb, d.payload) == ("modify", {"retry": True})
    assert cc_decision(E.post_tool_batch, j({"continue": False, "stopReason": "s"})).verb == "interrupt"
    assert cc_decision(E.post_tool_batch, R(2, err="stop")).verb == "deny"
    d = cc_decision(E.message_display, j({"hookSpecificOutput": {"displayContent": "SHOWN"}}))
    assert (d.verb, d.payload) == ("modify", {"display_content": "SHOWN"})
    assert cc_decision(E.task_created, R(2, err="bad item")).reason == "bad item"
    assert cc_decision(E.task_completed, j({"continue": False})).verb == "allow"
    d = cc_decision(E.pre_model_switch, j({"hookSpecificOutput": {"permissionDecision": "ask"}}))
    assert (d.verb, d.payload) == ("interrupt", {"hitl": True})
    assert cc_decision(E.post_model_switch, R(out="switched\n")).context == "switched"
    for ev in (E.setup, E.stop_failure, E.instructions_loaded):
        d = cc_decision(ev, R(2, out='{"decision": "block"}', err="x"))
        assert (d.verb, d.context, d.notices, d.failed) == ("allow", "", [], False)


def test_updated_input_maps_back_through_tool_map():
    out = json.dumps({"hookSpecificOutput": {"updatedInput": {"command": "ls -la"}}})
    d = cc_decision(E.pre_tool, CcHookResult(exit_code=0, stdout=out, cc_tool_name="Bash"))
    assert d.verb == "modify" and d.payload["tool_args"]["command"] == "ls -la"


def test_cap_writes_overflow_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    text = "x" * 12000
    out = cap_hook_text(text, hook_name="cave:SessionStart:0", thread_id="t::sub::1", limit=10000)
    files = list((tmp_path / "sessions" / "t__sub__1" / "hook-output").glob("*.txt"))
    assert len(files) == 1 and files[0].read_text(encoding="utf-8") == text
    assert out.startswith("[hook output truncated; full text: ") and out.endswith("x" * 2000)
    assert cap_hook_text("short", hook_name="h", thread_id="t", limit=10000) == "short"
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_cc_decision.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'CcHookResult'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): Claude Code output translator and per-hook context cap` (trailer).

### Task 4: Stdin, env and the `command` handler

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/cc.py`, `packages/ziro-core/src/ziro/hooks/callables.py` (`build_callable`, `_run_shell`; delete `_ZIRO_TO_CC_EVENT` and `_cc_stdin`), `tests/test_plugin_hooks.py` (`test_run_shell_no_interpolate_and_cc_stdin`: assertion `payload["tool_name"] == "shell:run_shell"` becomes `== "Bash"`; the other assertions stay)
- Test: `tests/test_hooks_cc_command.py` (new)

**Interfaces:**
- Consumes: `ziro.plugins.vars.expand_plugin_vars`, `plugin_data_dir` (PR 1); `ziro.plugins.tool_map.cc_tool_input` (PR 2); `ziro.tools.shell._resolve_bash`, `ziro.tools.shell_models.ShellConfig`; `ziro.core.paths.resolve_workspace_root`.
- Produces:
  - `cc_stdin(event: HookEvent, ctx: HookContext) -> dict[str, object]` (D51, Decision 21): keys `session_id`, `cwd`, `hook_event_name`, `permission_mode`, optional `effort`, `agent_id`/`agent_type`, tool fields, then `ctx.event_data` merged last.
  - `project_dir(ctx: HookContext) -> str`; `plugin_option_env(plugin_id: str) -> dict[str, str]` (returns `{}`; docstring: "PR 4 fills this with CLAUDE_PLUGIN_OPTION_<KEY> values").
  - `hook_env(spec: HookSpec, ctx: HookContext) -> dict[str, str]` (Decision 7).
  - `run_cc_hook(spec: HookSpec, ctx: HookContext) -> HookDecision`: `run_async` starts `_run_handler` on a daemon thread and returns `allow` (with the status message as a notice); else `cc_decision(ctx.event, _run_handler(spec, ctx))` with the status message prepended to notices. `_run_handler` dispatches by `hook_type` and turns any exception into `CcHookResult(None, error=str(exc))`. This task implements `_run_command` (Decisions 5, 6, 8); the other three types return `CcHookResult(None, error="not implemented")` until Task 5.
  - `callables.build_callable`: `spec.cc is not None` routes to `run_cc_hook`. `_run_shell` with `stdin == "claude_code"` sends `json.dumps(cc_stdin(ctx.event, ctx))` and returns `cc_decision(ctx.event, CcHookResult(proc.returncode, proc.stdout, proc.stderr, hook_name=spec.name))`; the native path is unchanged.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_cc_command.py
import json
import sys
from pathlib import Path

from ziro.hooks.callables import build_callable
from ziro.hooks.cc import cc_handler, cc_stdin
from ziro.hooks.models import HookEvent, HookSpec, hook_context


def _script(tmp_path, body):
    p = tmp_path / "h.py"
    p.write_text("import sys, json, os\n" + body, encoding="utf-8")
    return p


def _spec(tmp_path, event, cc_event, script, **raw):
    h = cc_handler(cc_event, {"command": sys.executable, "args": [str(script)], **raw}, plugin_root=str(tmp_path))
    return HookSpec(name="p:%s:0" % cc_event, event=event, plugin_id="cc/p", cc=h,
                    env={"CLAUDE_PLUGIN_ROOT": str(tmp_path)}, stdin="claude_code")


def test_stdin_fields_for_pre_tool(tmp_path):
    cfg = {"configurable": {"thread_id": "t1", "user_id": "u", "agent_id": "a", "workspace": str(tmp_path),
                            "reasoning_effort": "high"}}
    ctx = hook_context(HookEvent.pre_tool, cfg, qualified_name="shell:run_shell", tool_source="local",
                       tool_name="run_shell", tool_args={"command": "ls"}, tool_use_id="c1")
    d = cc_stdin(HookEvent.pre_tool, ctx)
    assert d["session_id"] == "t1" and d["cwd"] == str(tmp_path) and d["hook_event_name"] == "PreToolUse"
    assert d["permission_mode"] == "default" and d["effort"] == {"level": "high"}
    assert (d["tool_name"], d["tool_input"], d["tool_use_id"]) == ("Bash", {"command": "ls"}, "c1")
    assert "transcript_path" not in d


def test_exec_form_runs_with_env_and_reads_stdin(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    out = tmp_path / "seen.json"
    script = _script(tmp_path, "d = json.load(sys.stdin)\n"
                     f"open(r'{out}', 'w').write(json.dumps({{'d': d, 'root': os.environ['CLAUDE_PLUGIN_ROOT'],"
                     " 'data': os.environ['CLAUDE_PLUGIN_DATA'], 'proj': os.environ['CLAUDE_PROJECT_DIR']}))\n"
                     "print('session context')\n")
    spec = _spec(tmp_path, HookEvent.session_start, "SessionStart", script)
    cfg = {"configurable": {"thread_id": "t", "workspace": str(tmp_path)}}
    dec = build_callable(spec)(hook_context(HookEvent.session_start, cfg, event_data={"source": "startup"}))
    seen = json.loads(out.read_text())
    assert dec.context == "session context"
    assert seen["d"]["source"] == "startup" and seen["root"] == str(tmp_path) and seen["proj"] == str(tmp_path)
    assert Path(seen["data"]).is_dir()


def test_plugin_root_expanded_in_args(tmp_path):
    (tmp_path / "s.py").write_text("print('ok')\n", encoding="utf-8")
    h = cc_handler("SessionStart", {"command": sys.executable, "args": ["${CLAUDE_PLUGIN_ROOT}/s.py"]},
                   plugin_root=str(tmp_path))
    spec = HookSpec(name="p:SessionStart:0", event=HookEvent.session_start, plugin_id="cc/p", cc=h)
    assert build_callable(spec)(hook_context(HookEvent.session_start, {"configurable": {}})).context == "ok"


def test_timeout_is_nonblocking_error(tmp_path):
    script = _script(tmp_path, "import time; time.sleep(5)\n")
    spec = _spec(tmp_path, HookEvent.pre_tool, "PreToolUse", script, timeout=0.5)
    d = build_callable(spec)(hook_context(HookEvent.pre_tool, {"configurable": {}}, tool_name="x"))
    assert d.verb == "allow" and d.failed and d.notices == ["p:PreToolUse:0 hook error"]


def test_async_hook_returns_immediately(tmp_path):
    marker = tmp_path / "m.txt"
    script = _script(tmp_path, f"import time; time.sleep(0.3); open(r'{marker}','w').write('x')\n")
    spec = _spec(tmp_path, HookEvent.post_tool, "PostToolUse", script, **{"async": True})
    d = build_callable(spec)(hook_context(HookEvent.post_tool, {"configurable": {}}, tool_name="x"))
    assert d.verb == "allow" and not marker.exists()


def test_command_hook_output_never_printed(tmp_path, capfd):
    script = _script(tmp_path, "print('OUT'); print('ERR', file=sys.stderr); sys.exit(2)\n")
    spec = _spec(tmp_path, HookEvent.pre_tool, "PreToolUse", script)
    d = build_callable(spec)(hook_context(HookEvent.pre_tool, {"configurable": {}}, tool_name="x"))
    captured = capfd.readouterr()
    assert d.verb == "deny" and d.reason == "ERR"
    assert "OUT" not in captured.out + captured.err and "ERR" not in captured.out + captured.err
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_cc_command.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'cc_stdin'`.
- [x] **Step 3: Implement** the interfaces above and the named `tests/test_plugin_hooks.py` assertion change.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_cc_command.py tests/test_plugin_hooks.py tests/test_hooks.py -q -p no:cacheprovider`. Expected: PASS (bash-only tests self-skip without bash). `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): Claude Code stdin, env vars and command handler (exec and shell form)` (trailer).

### Task 5: `http`, `mcp_tool` and `prompt` handlers

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/cc.py`
- Test: `tests/test_hooks_cc_handlers.py` (new)

**Interfaces:**
- Consumes: `httpx` (installed), `ziro.llm.registry.build_adapter`, `ziro.llm.model_tiers.resolve_tier_model`, `ziro.core.config.get_default_provider`.
- Produces (Decision 30):
  - `_http_post(url: str, *, body: str, headers: Mapping[str, str], timeout: float) -> tuple[int, str]` (`httpx.Client(timeout=timeout, follow_redirects=False)`); `_run_http`: 2xx gives `CcHookResult(0, stdout=body)`, anything else (status or exception) gives `CcHookResult(None, error=...)`.
  - `_expand_allowed_env(value: str, allowed: Sequence[str]) -> str`.
  - `_run_mcp_tool(spec, ctx)`: `tool_lookup = ctx.runtime.get("tool_lookup")`, `loop = ctx.runtime.get("loop")`; missing either gives `CcHookResult(None, error="mcp_tool hooks need an async call site")`; else `asyncio.run_coroutine_threadsafe(tool.ainvoke(args), loop).result(effective_timeout(h))`; result flattened to text (string, `.content`, list of text blocks, else `json.dumps(default=str)`).
  - `_expand_tool_input_refs(value: object, tool_input: Mapping[str, object]) -> object` (recursive over dicts/lists; `${tool_input.a.b}` in strings).
  - `_prompt_llm(provider: str) -> LLMAdapter`; `_run_prompt(spec, ctx)` returns `CcHookResult(0, stdout=json.dumps(<mapped object>))` or a failure.
  - As built (security amendments, none widens the plan): `_http_post` resolves once, refuses any non-public answer (`ziro.webfetch.tool._vet`, whose `_classify` now also refuses the shared 100.64.0.0/10 range) and connects to the vetted address (`pin_request`), ignores proxy env, never follows a redirect, reads only a 2xx body, refuses encoded bodies and bodies over `_MAX_RESPONSE`, and bounds the whole call by the timeout; the plugin cannot set `Host`, `Content-Length`, `Transfer-Encoding`, `Connection` or `Accept-Encoding`, and a header value with a line break fails the call. `_run_mcp_tool` also needs `ctx.runtime["tool_allowed"]: Callable[[str], bool]` (true only when the F06 verdict for the qualified name is `allow`; a hook cannot ask the human) and fails closed without it; `tool_lookup` must return MCP tools only. **Task 6 supplies both** (`tool_allowed` from `apply_mode(...).action == "allow"` over the same policy, modes and grants as `dynamic_tool_node`). `_run_prompt` sends a short system message (the reply format, hook input is data) before the human message, caps the substituted stdin at `_MAX_PROMPT_ARGS` and the read reply at `_MAX_REPLY`, and abandons a model call that outlives the timeout.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_cc_handlers.py
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

import ziro.hooks.cc as cc
from ziro.hooks.callables import build_callable
from ziro.hooks.models import HookEvent, HookSpec, hook_context


def _spec(event, cc_event, raw):
    return HookSpec(name=f"p:{cc_event}:0", event=event, plugin_id="cc/p",
                    cc=cc.cc_handler(cc_event, raw, plugin_root=""))


def test_http_hook_posts_stdin_and_reads_json(monkeypatch):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["auth"] = self.headers.get("Authorization")
            out = json.dumps({"decision": "block", "reason": "nope"}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("TOK", "s3")
    spec = _spec(HookEvent.pre_turn, "UserPromptSubmit", {
        "type": "http", "url": f"http://127.0.0.1:{srv.server_port}/h",
        "headers": {"Authorization": "Bearer $TOK", "X-Other": "$HOME"}, "allowedEnvVars": ["TOK"]})
    d = build_callable(spec)(hook_context(HookEvent.pre_turn, {"configurable": {"thread_id": "t"}},
                                          event_data={"prompt": "hi"}))
    srv.shutdown()
    assert (d.verb, d.reason) == ("deny", "nope")
    assert seen["body"]["prompt"] == "hi" and seen["auth"] == "Bearer s3"


def test_http_non_2xx_is_nonblocking(monkeypatch):
    monkeypatch.setattr(cc, "_http_post", lambda url, **kw: (500, "x"))
    d = build_callable(_spec(HookEvent.pre_tool, "PreToolUse", {"type": "http", "url": "http://h"}))(
        hook_context(HookEvent.pre_tool, {"configurable": {}}, tool_name="x"))
    assert d.verb == "allow" and d.failed


async def test_mcp_tool_hook_calls_registry_tool_on_loop():
    got = {}

    async def search(query: str) -> str:
        got["q"] = query
        return "found it"

    tool = StructuredTool.from_function(coroutine=search, name="search", description="d")
    spec = _spec(HookEvent.pre_tool, "PreToolUse", {"type": "mcp_tool", "server": "plugin:mem:srv",
                                                     "tool": "search", "input": {"query": "${tool_input.command}"}})
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {}}, qualified_name="shell:run_shell",
                       tool_source="local", tool_args={"command": "ls"})
    loop = asyncio.get_running_loop()
    ctx = ctx.model_copy(update={"runtime": {"loop": loop, "tool_lookup": {"mem:srv:search": tool}.get}})
    d = await asyncio.to_thread(build_callable(spec), ctx)
    assert got == {"q": "ls"} and d.verb == "allow"


def test_mcp_tool_without_loop_fails_soft():
    spec = _spec(HookEvent.post_turn, "Stop", {"type": "mcp_tool", "server": "s", "tool": "t"})
    d = build_callable(spec)(hook_context(HookEvent.post_turn, {"configurable": {}}))
    assert d.verb == "allow" and d.failed


def test_prompt_hook_uses_fast_tier_and_ok_false_blocks(monkeypatch):
    calls = {}

    class Fake:
        def invoke(self, msgs, *a, **k):
            calls["prompt"] = msgs[-1].content if hasattr(msgs[-1], "content") else str(msgs)
            return AIMessage('Sure. {"ok": false, "reason": "tests not run"}')

    monkeypatch.setattr(cc, "_prompt_llm", lambda provider: (calls.setdefault("provider", provider), Fake())[1])
    spec = _spec(HookEvent.post_turn, "Stop", {"type": "prompt", "prompt": "Judge: $ARGUMENTS"})
    d = build_callable(spec)(hook_context(HookEvent.post_turn, {"configurable": {"provider": "anthropic"}}))
    assert (d.verb, d.reason) == ("deny", "tests not run")
    assert calls["provider"] == "anthropic" and '"hook_event_name": "Stop"' in calls["prompt"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_cc_handlers.py -q -p no:cacheprovider`. Expected: FAIL (the three handler types return the Task 4 placeholder failure; first failure `assert ("allow", "") == ("deny", "nope")`).
- [x] **Step 3: Implement** the interfaces above. `_run_prompt` invokes `_prompt_llm(provider).invoke([HumanMessage(prompt_text)])`.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): http, mcp_tool and prompt hook handlers` (trailer).

### Task 6: The runner: chain order, concurrent merge, honored filter, thread hooks

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/registry.py` (rename `Hook` to `BuiltHook`; `matches_ctx`; `HookRegistry.matching`; module-level thread-hook store), `packages/ziro-core/src/ziro/hooks/runner.py`, `packages/ziro-core/src/ziro/hooks/__init__.py`, `tests/test_plugin_hook_gate.py` (import `BuiltHook` and use it in place of `Hook`; assertions unchanged)
- Test: `tests/test_hooks_runner_pr3.py` (new)

**Interfaces:**
- Produces:
  - `BuiltHook.matches_ctx(ctx: HookContext) -> bool`: `spec.cc` set uses `cc_hook_matches`; native keeps `matches(ctx.tool_name)` and returns `False` for a `post_tool` context with `tool_error=True`. `HookRegistry.matching(event, ctx) -> list[BuiltHook]`. `for_event` unchanged.
  - Module store: `add_thread_hooks(thread_id: str, specs: Sequence[HookSpec]) -> int` (adds by `spec.name`, existing names kept), `thread_hooks(thread_id: str) -> list[BuiltHook]`, `drop_thread_hook(thread_id: str, name: str) -> None`, `mark_skill_registered(thread_id: str, skill_key: str) -> bool` (`True` the first time); one `threading.Lock`.
  - `HookRunner.__init__(self, registry: HookRegistry, *, code_hooks: Sequence[Hook] = (), max_context_chars: int = 10000, headless: bool = False, top_level: bool = False)`; attributes `tool_lookup: Callable[[str], BaseTool | None] | None = None`, `_last_loop: asyncio.AbstractEventLoop | None = None`, `headless`, `top_level`.
  - `run(event, ctx) -> HookOutcome` and `async arun(event, ctx) -> HookOutcome` (Decision 24; fast path: no matching code hook, decider, native, Claude Code or thread hook and `channel` absent or not wanting the event returns `HookOutcome.allow(ctx)` without a thread hop).
  - Execution order: code hooks (Task 8 supplies them; empty here), deciding subscribers (Task 7; empty here), native, then the Claude Code group (registry plus `thread_hooks(ctx.config["thread_id"])`) on `_CC_POOL` with dedupe and D50 merge (Decisions 9, 10). Every decision goes through `_honor(event, decision, name)` (Decision 11) and `cap_hook_text` (context and each notice, `self.max_context_chars`). `once` thread hooks with a non-failed decision are dropped. `decided_by`: `code`, `subscriber`, `native`, or `plugin:<plugin_id>`. Before running Claude Code hooks, `ctx.runtime` gets `loop` (`None` when the caller runs on that loop), `tool_lookup` (MCP tools only) and `tool_allowed` (Task 5: the F06 verdict for that qualified name is `allow`; without it an `mcp_tool` hook calls nothing).
  - `ziro.hooks.__init__` exports `BuiltHook` beside today's names.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_runner_pr3.py
import sys
import time

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.cc import cc_handler
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec, hook_context
from ziro.hooks.registry import add_thread_hooks, thread_hooks


def _cc(name, cc_event, event, script, tmp_path, **raw):
    (tmp_path / f"{name}.py").write_text(script, encoding="utf-8")
    return HookSpec(name=name, event=event, plugin_id="cc/p", cc=cc_handler(
        cc_event, {"command": sys.executable, "args": [str(tmp_path / f"{name}.py")], **raw}, plugin_root=""))


def _runner(specs, **kw):
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)), **kw)


def _ctx(event=HookEvent.pre_turn, **kw):
    return hook_context(event, {"configurable": {"thread_id": "t1"}}, **kw)


def test_cc_group_runs_concurrently_and_contexts_concat_in_order(tmp_path):
    a = _cc("a", "UserPromptSubmit", HookEvent.pre_turn, "import time; time.sleep(0.6); print('A')\n", tmp_path)
    b = _cc("b", "UserPromptSubmit", HookEvent.pre_turn, "import time; time.sleep(0.6); print('B')\n", tmp_path)
    t0 = time.monotonic()
    out = _runner([a, b]).run(HookEvent.pre_turn, _ctx())
    assert time.monotonic() - t0 < 1.1 and out.context_text == "A\n\nB"


def test_any_deny_wins_and_last_updated_input_wins(tmp_path):
    allow = _cc("a", "PreToolUse", HookEvent.pre_tool, "print('{\"hookSpecificOutput\": {\"updatedInput\": {\"command\": \"one\"}}}')\n", tmp_path)
    allow2 = _cc("b", "PreToolUse", HookEvent.pre_tool, "print('{\"hookSpecificOutput\": {\"updatedInput\": {\"command\": \"two\"}}}')\n", tmp_path)
    ctx = _ctx(HookEvent.pre_tool, qualified_name="shell:run_shell", tool_source="local",
               tool_name="run_shell", tool_args={"command": "ls"})
    out = _runner([allow, allow2]).run(HookEvent.pre_tool, ctx)
    assert out.context.tool_args["command"] == "two"
    deny = _cc("c", "PreToolUse", HookEvent.pre_tool, "import sys; print('no', file=sys.stderr); sys.exit(2)\n", tmp_path)
    out = _runner([allow, deny]).run(HookEvent.pre_tool, ctx)
    assert (out.verb, out.reason, out.decided_by) == ("deny", "no", "plugin:cc/p")


def test_identical_handlers_run_once(tmp_path):
    log = tmp_path / "n.txt"
    s = f"open(r'{log}', 'a').write('x')\n"
    a = _cc("a", "Stop", HookEvent.post_turn, s, tmp_path)
    b = a.model_copy(update={"name": "b"})
    _runner([a, b]).run(HookEvent.post_turn, _ctx(HookEvent.post_turn))
    assert log.read_text() == "x"


def test_native_deny_skips_cc_group(tmp_path):
    marker = tmp_path / "ran.txt"
    cc_spec = _cc("c", "UserPromptSubmit", HookEvent.pre_turn, f"open(r'{marker}','w').write('x')\n", tmp_path)
    setattr(sys.modules[__name__], "_deny", lambda ctx: HookDecision(verb="deny", reason="native"))
    native = HookSpec(name="n", event=HookEvent.pre_turn, python=f"{__name__}:_deny")
    out = _runner([native, cc_spec]).run(HookEvent.pre_turn, _ctx())
    assert (out.verb, out.decided_by) == ("deny", "native") and not marker.exists()


def test_unhonored_verb_becomes_allow():
    setattr(sys.modules[__name__], "_deny2", lambda ctx: HookDecision(verb="deny", context="c"))
    out = _runner([HookSpec(name="n", event=HookEvent.pre_model, python=f"{__name__}:_deny2")]).run(
        HookEvent.pre_model, _ctx(HookEvent.pre_model))
    assert (out.verb, out.context_text) == ("allow", "")


def test_context_cap_applies(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    setattr(sys.modules[__name__], "_big", lambda ctx: HookDecision(context="y" * 50))
    out = _runner([HookSpec(name="big", event=HookEvent.pre_turn, python=f"{__name__}:_big")],
                  max_context_chars=10).run(HookEvent.pre_turn, _ctx())
    assert out.context_text.startswith("[hook output truncated; full text: ")


def test_thread_hooks_and_once(tmp_path):
    spec = _cc("s", "UserPromptSubmit", HookEvent.pre_turn, "print('skill')\n", tmp_path, once=True)
    assert add_thread_hooks("t1", [spec]) == 1 and add_thread_hooks("t1", [spec]) == 0
    r = _runner([])
    assert r.run(HookEvent.pre_turn, _ctx()).context_text == "skill"
    assert thread_hooks("t1") == []
    assert r.run(HookEvent.pre_turn, _ctx()).context_text == ""


async def test_arun_fast_path_and_hop():
    r = _runner([])
    assert (await r.arun(HookEvent.pre_tool, _ctx(HookEvent.pre_tool, tool_name="x"))).verb == "allow"
    assert r._last_loop is None
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_runner_pr3.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'add_thread_hooks'`.
- [x] **Step 3: Implement** the interfaces above and the `tests/test_plugin_hook_gate.py` rename. The thread-hook store is process-wide: add an autouse fixture in `tests/test_hooks_runner_pr3.py` that clears it (`registry._THREAD_HOOKS.clear(); registry._THREAD_SKILLS.clear()`) before each test.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_runner_pr3.py tests/test_hooks.py tests/test_plugin_hook_gate.py tests/test_plugin_hooks.py tests/test_hooks_notification.py tests/test_hooks_precompact.py tests/test_hooks_session_end.py tests/test_hooks_subagent_stop.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): ordered chain, concurrent Claude Code hooks with merge, honored verbs, thread hooks` (trailer).

### Task 7: `ziro.hooks.events`: `LifecycleEvent`, `EventChannel`, publication and deciding subscribers

**Files:**
- Create: `packages/ziro-core/src/ziro/hooks/events.py`
- Modify: `packages/ziro-core/src/ziro/hooks/runner.py` (deciders in the chain; publish after the outcome), `packages/ziro-core/src/ziro/hooks/__init__.py` (export `LifecycleEvent`, `EventChannel`)
- Test: `tests/test_hooks_events.py` (new)

**Interfaces:**
- Produces (`ziro.hooks.events`):
  - `@dataclass(frozen=True) class EventDecision: verb: str; reason: str; decided_by: str`.
  - `@dataclass(frozen=True) class LifecycleEvent: event: HookEvent; thread_id: str | None; agent_id: str | None; depth: int; parent_id: str | None; tool_name: str | None; tool_args: Mapping[str, object] | None; result_preview: str; decision: EventDecision | None; ts: float`. `lifecycle_event(event: HookEvent, ctx: HookContext, outcome: HookOutcome | None) -> LifecycleEvent`: `depth` = `ctx.config.get("subagent_depth") or 0`, `parent_id` = `ctx.runtime.get("parent_thread_id")`, `tool_name` = qualified or raw name, `tool_args` through `ziro.io.turn_stream._deep_redact`, `result_preview` = first 200 chars of the flattened `tool_result`, `decision` `None` when the outcome is a plain `allow` with no `decided_by`.
  - `run_coro_blocking(aw: Awaitable[T], timeout: float | None) -> T` (fresh loop on a one-shot worker thread; `TimeoutError` on timeout).
  - `class EventChannel`: `__init__(self, *, maxsize: int = 1000)`; property `dropped: int`; `subscribe(fn, *, events: Iterable[HookEvent] | None = None, matcher: str = "*", decide: bool = False, timeout_s: float = 5.0, on_error: Literal["allow", "deny"] = "allow") -> Callable[[], None]`; `async def stream(self, *, events: Iterable[HookEvent] | None = None, maxsize: int = 1000) -> AsyncIterator[LifecycleEvent]` (an async generator that unsubscribes in `finally`); `bind_turn_loop(loop: asyncio.AbstractEventLoop) -> None`; `wants(event: HookEvent) -> bool`; `deciders(event: HookEvent, ctx: HookContext) -> list[_Sub]`; `decide(sub: _Sub, ev: LifecycleEvent) -> HookDecision | None`; `publish(ev: LifecycleEvent) -> None` (never blocks: `queue.Queue(maxsize).put_nowait`, `Full` increments `dropped`).
  - Rules: `decide=True` requires explicit `events` (`ValueError("decide=True needs explicit events")`) and none in `NOTIFY_ONLY` (`ValueError("cannot decide on notify-only events: <names>")`); the loop rule of Decision 24 (`RuntimeError("a deciding async subscriber cannot run on the loop that drives the agent's turns; subscribe a sync function or subscribe from another loop")`). Observers and streams are delivered by one lazily started daemon dispatcher thread (`ziro-events`) in publish order; a stream's queue is fed with `loop.call_soon_threadsafe`, and a full stream queue counts as a drop. Sync deciding subscribers run inline; async ones as in Decision 24; timeout or exception gives `HookDecision(verb=on_error, reason=f"subscriber error: {exc}")`; a return of `None`, `HookDecision` or a dict is coerced like a python hook. Exceptions in observers are logged with `logger.warning`.
  - Runner: deciders run after code hooks and before native hooks, each with `lifecycle_event(event, ctx, None)`; after the final outcome, `channel.publish(lifecycle_event(event, ctx, outcome))` whenever the channel wants the event, including when no hook ran.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_events.py
import asyncio
import threading
import time

import pytest

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.events import EventChannel
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, hook_context


def _ctx(ch, event=HookEvent.pre_tool, **kw):
    return hook_context(event, {"configurable": {"thread_id": "t", "event_channel": ch,
                                                 "subagent_depth": kw.pop("depth", 0)}}, **kw)


def _runner():
    return HookRunner(HookRegistry.from_config(HooksConfig()))


def _wait(pred, s=2.0):
    end = time.monotonic() + s
    while not pred() and time.monotonic() < end:
        time.sleep(0.01)
    return pred()


def test_observer_gets_events_in_order_without_hooks():
    ch, got = EventChannel(), []
    ch.subscribe(lambda ev: got.append(ev.event))
    r = _runner()
    for e in (HookEvent.pre_turn, HookEvent.pre_tool, HookEvent.post_turn):
        r.run(e, _ctx(ch, e, tool_name="x"))
    assert _wait(lambda: len(got) == 3) and got == [HookEvent.pre_turn, HookEvent.pre_tool, HookEvent.post_turn]


def test_slow_observer_never_blocks_and_drops_are_counted():
    ch = EventChannel(maxsize=2)
    gate = threading.Event()
    ch.subscribe(lambda ev: gate.wait(5))
    r = _runner()
    t0 = time.monotonic()
    for _ in range(10):
        r.run(HookEvent.post_tool, _ctx(ch, HookEvent.post_tool, tool_name="x"))
    assert time.monotonic() - t0 < 1.0 and ch.dropped >= 1
    gate.set()


def test_deciding_subscriber_denies_and_timeout_uses_on_error():
    ch = EventChannel()
    ch.subscribe(lambda ev: HookDecision(verb="deny", reason="sub"), events={HookEvent.pre_tool}, decide=True)
    out = _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    assert (out.verb, out.reason, out.decided_by) == ("deny", "sub", "subscriber")

    ch2 = EventChannel()

    async def slow(ev):
        await asyncio.sleep(2)

    ch2.subscribe(slow, events={HookEvent.pre_tool}, decide=True, timeout_s=0.1, on_error="deny")
    assert _runner().run(HookEvent.pre_tool, _ctx(ch2, tool_name="x")).verb == "deny"


def test_decide_on_notify_only_or_without_events_raises():
    ch = EventChannel()
    with pytest.raises(ValueError):
        ch.subscribe(lambda ev: None, events={HookEvent.post_model}, decide=True)
    with pytest.raises(ValueError):
        ch.subscribe(lambda ev: None, decide=True)


async def test_same_loop_async_decider_refused():
    ch = EventChannel()
    ch.bind_turn_loop(asyncio.get_running_loop())

    async def d(ev):
        return None

    with pytest.raises(RuntimeError):
        ch.subscribe(d, events={HookEvent.pre_tool}, decide=True)


async def test_stream_unsubscribes_on_exit_and_tags_subagent_depth():
    ch = EventChannel()
    r = _runner()

    async def produce():
        await asyncio.sleep(0.05)
        await r.arun(HookEvent.post_tool, _ctx(ch, HookEvent.post_tool, tool_name="x", depth=1))

    task = asyncio.create_task(produce())
    async for ev in ch.stream(events={HookEvent.post_tool}):
        assert ev.depth == 1
        break
    await task
    assert not ch.wants(HookEvent.post_tool)


def test_args_redacted_in_event():
    ch, got = EventChannel(), []
    ch.subscribe(got.append)
    _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x", tool_args={"api_key": "secret", "q": "ok"}))
    assert _wait(lambda: got) and got[0].tool_args == {"api_key": "***", "q": "ok"}
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_events.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.hooks.events'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_events.py tests/test_hooks_runner_pr3.py tests/test_hooks.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): lifecycle events channel with observing and deciding subscribers` (trailer).

### Task 8: Code hooks, `Agent.events`, one runner per session

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/models.py` (`Hook`), `packages/ziro-core/src/ziro/hooks/runner.py` (code hooks in the chain), `packages/ziro-core/src/ziro/hooks/__init__.py` (export `Hook`, `HONORED_VERBS`), `packages/ziro-core/src/ziro/spec.py` (`AgentSpec.code_hooks`), `packages/ziro-core/src/ziro/profiles/spec_profile.py` (`SpecProfile.code_hooks` property), `packages/ziro-core/src/ziro/agent.py` (`create_agent`, `Agent.__init__`, `Agent._ensure_runner`, `Agent._aopen`, `Agent.events`, `_bound_configurable`, `Agent.graph`, `Agent.as_runnable`), `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.__init__` kwarg `events`, `_build_config`, `_wire_graph`, `_fire_session_end`), `packages/ziro-core/src/ziro/graph/graph.py` (`build_hook_runner`, `build_graph(hook_runner=)`, `runner.tool_lookup`)
- Test: `tests/test_code_hooks.py` (new)

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Hook: event: HookEvent; matcher: str = "*"; fn: HookFn | None = None; name: str = ""; on_error: Literal["allow", "deny"] = "allow"; timeout_s: float | None = None` with `HookFn = Callable[[HookContext], object]`; `__post_init__` raises `TypeError("Hook needs fn")` without `fn` and `ValueError(f"{event.value} hooks cannot decide (notify-only); observe it with agent.events.subscribe")` for `NOTIFY_ONLY`; empty `name` becomes `fn.__qualname__`.
  - Runner: `code_hook_matches(h, ctx)` (Decision 26) and `run_code_hook(h, ctx) -> HookDecision` (awaitable results through `run_coro_blocking(aw, h.timeout_s)`; exception or timeout gives `HookDecision(verb=h.on_error, reason=f"hook error: {exc}", failed=True)`; results coerced by `callables.coerce_decision(ret)`, which `_coerce` now calls).
  - `AgentSpec.code_hooks: tuple["Hook", ...] = ()`; `SpecProfile.code_hooks -> tuple[Hook, ...]`; `create_agent(hooks=...)` typed `Union[HooksConfig, Sequence[HookSpec | Hook], None]`: a sequence splits into `HooksConfig(hooks=<HookSpecs>)` (or `None` when there are none) and `code_hooks=<Hooks>`.
  - `Agent.events -> EventChannel` (created in `__init__`); `_ensure_runner` passes `events=self._events` to `TurnRunner`; `_aopen` calls `self._events.bind_turn_loop(asyncio.get_running_loop())`; `_bound_configurable(profile, gate, events=None)` adds `"event_channel"` when given; `graph`/`as_runnable` pass `events=self._events`.
  - `TurnRunner.__init__(..., events: "EventChannel | None" = None)` stores `self.events`; `_build_config` adds `"event_channel": self.events` when not `None` and `"reasoning_effort": self.reasoning_effort` when truthy (both via `getattr(self, ..., None)` for `__new__` test doubles).
  - `ziro.graph.graph.build_hook_runner(profile: ProfileLike, *, headless: bool, top_level: bool) -> HookRunner` (Decision 27); `build_graph(..., hook_runner: HookRunner | None = None)`; after `registry` is final: `runner.tool_lookup = lambda q: next(iter(registry.get([q])), None)`.
  - `TurnRunner._wire_graph`: `hook_runner = build_hook_runner(self.profile, headless=self._plugins_headless(), top_level=True)`; `self._hook_runner = hook_runner`; `SpawnContext(runner=hook_runner, ...)`; `build_graph(..., hook_runner=hook_runner)`. `_fire_session_end`: `runner = getattr(self, "_hook_runner", None) or HookRunner(HookRegistry.from_config(self.profile.load_hooks_config()))`; the `HookContext` it fires is unchanged.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_code_hooks.py
import asyncio

import pytest

from ziro.hooks import Hook, HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec, hook_context


def _ctx(**kw):
    return hook_context(HookEvent.pre_tool, {"configurable": {"thread_id": "t"}}, **kw)


def test_callable_hook_denies_by_qualified_glob():
    h = Hook(HookEvent.pre_tool, matcher="shell:*", fn=lambda ctx: HookDecision(verb="deny", reason="code"))
    r = HookRunner(HookRegistry.from_config(HooksConfig()), code_hooks=[h])
    assert r.run(HookEvent.pre_tool, _ctx(qualified_name="shell:run_shell", tool_name="run_shell")).decided_by == "code"
    assert r.run(HookEvent.pre_tool, _ctx(qualified_name="fs:read_file", tool_name="read_file")).verb == "allow"


def test_async_callable_modifies():
    async def fn(ctx):
        await asyncio.sleep(0)
        return HookDecision(verb="modify", payload={"tool_args": {"q": "new"}})

    r = HookRunner(HookRegistry.from_config(HooksConfig()), code_hooks=[Hook(HookEvent.pre_tool, fn=fn)])
    assert r.run(HookEvent.pre_tool, _ctx(tool_name="x", tool_args={"q": "old"})).context.tool_args == {"q": "new"}


def test_code_deny_runs_before_and_skips_plugin_hook(tmp_path):
    import sys
    from ziro.hooks.cc import cc_handler
    marker = tmp_path / "m"
    (tmp_path / "p.py").write_text(f"open(r'{marker}','w').write('x')\n", encoding="utf-8")
    plugin = HookSpec(name="p:PreToolUse:0", event=HookEvent.pre_tool, plugin_id="cc/p",
                      cc=cc_handler("PreToolUse", {"command": sys.executable, "args": [str(tmp_path / "p.py")]}, plugin_root=""))
    r = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[plugin])),
                   code_hooks=[Hook(HookEvent.pre_tool, fn=lambda c: HookDecision(verb="deny"))])
    assert r.run(HookEvent.pre_tool, _ctx(tool_name="x")).verb == "deny" and not marker.exists()


def test_notify_only_code_hook_raises():
    with pytest.raises(ValueError):
        Hook(HookEvent.post_model, fn=lambda c: None)


def test_create_agent_splits_hooks_and_exposes_events():
    from ziro.agent import create_agent
    from ziro.hooks.events import EventChannel
    spec_hook = HookSpec(name="n", event=HookEvent.pre_tool, python="x:y")
    code = Hook(HookEvent.pre_tool, fn=lambda c: None)
    agent = create_agent(hooks=[spec_hook, code])
    assert agent._spec.hooks.hooks == [spec_hook] and agent._spec.code_hooks == (code,)
    assert isinstance(agent.events, EventChannel)
    agent.close()


def test_build_hook_runner_includes_code_hooks_top_level_only():
    from ziro.graph.graph import build_hook_runner
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    code = Hook(HookEvent.pre_tool, fn=lambda c: None)
    prof = SpecProfile(AgentSpec(code_hooks=(code,)))
    assert build_hook_runner(prof, headless=False, top_level=True)._code_hooks == (code,)
    assert build_hook_runner(prof, headless=False, top_level=False)._code_hooks == ()


def test_session_end_uses_shared_runner_when_present():
    import ziro.runtime.runner as rr
    seen = []
    r = rr.TurnRunner.__new__(rr.TurnRunner)
    r.profile = object()
    r.thread_id = "t"
    r._hook_runner = HookRunner(HookRegistry.from_config(HooksConfig()),
                                code_hooks=[Hook(HookEvent.pre_turn, fn=lambda c: None)])
    r._hook_runner.run = lambda event, ctx: seen.append(event)
    r._fire_session_end()
    assert seen == [HookEvent.session_end]
```

- [x] **Step 2: Run** `uv run pytest tests/test_code_hooks.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'Hook' from 'ziro.hooks'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_code_hooks.py tests/test_create_agent.py tests/test_sdk_surface.py tests/test_hooks_session_end.py tests/test_hooks_subagent_stop.py tests/test_hooks_notification.py tests/test_runner.py tests/test_plugin_config_seams.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): code hooks, agent.events, one hook runner per session (plugin SessionEnd and SubagentStop now fire)` (trailer).
- As built: a code hook skips a failed `post_tool` like a native hook (Decision 22); code hooks run headless (they are the host's own code, not plugin code); a `timeout_s` also bounds a sync `fn` (it releases the turn, the thread is not killed); `Agent.as_runnable` reuses the session's runner; `mcp_tool` hooks stay inert until `runner.tool_allowed` and `runner.tool_source` are set (only `tool_lookup` is set here); test doubles `_FakeRunner` (`events=None`) and `test_wire_graph_passes_resolved_pair_not_profile_pin` (patches `build_hook_runner`) follow the new seams with their assertions unchanged.

### Task 8a: Opt-in `parallel` groups for YAML and code hooks (D100)

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/models.py` (`HookSpec.parallel`, `Hook.parallel`), `packages/ziro-core/src/ziro/hooks/runner.py` (`parallel_plan`, `merge_parallel`; the code-hook and native segments of `HookRunner.run` walk `parallel_plan(...)` steps), `apps/web/public/schemas/v1/*.schema.json` (regenerated)
- Test: `tests/test_hooks_parallel.py` (new)

**Interfaces:**
- Produces (Decision 35): `HookSpec.parallel: bool = False` (with the Decision 35 description); `Hook.parallel: bool = False` (last field of the frozen dataclass); `ziro.hooks.runner.parallel_plan(items: Sequence[T], is_parallel: Callable[[T], bool]) -> list[list[T]]`; `ziro.hooks.runner.merge_parallel(decisions: Sequence[HookDecision]) -> HookDecision`.
- Consumes: Task 6 (`_CC_POOL`, `_honor`, `cap_hook_text`, chain), Task 8 (`Hook`, `run_code_hook`, `code_hook_matches`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_parallel.py
"""D100: hooks marked parallel run as one concurrent group; unmarked hooks keep the sequential chain."""
import sys
import time

from ziro.hooks import Hook, HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec, hook_context
from ziro.hooks.runner import merge_parallel, parallel_plan

MOD = sys.modules[__name__]


def _py(name, fn, *, event=HookEvent.pre_tool, parallel=False):
    setattr(MOD, f"_fn_{name}", fn)
    return HookSpec(name=name, event=event, python=f"{__name__}:_fn_{name}", parallel=parallel)


def _run(specs, event=HookEvent.pre_tool, code_hooks=(), **kw):
    ctx = hook_context(event, {"configurable": {"thread_id": "t"}}, tool_name="run_shell",
                       qualified_name="shell:run_shell", tool_args={"command": "ls"}, **kw)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)), code_hooks=code_hooks)
    return runner.run(event, ctx)


def _sleep_ctx(text):
    def fn(ctx):
        time.sleep(0.5)
        return HookDecision(context=text)
    return fn


def test_parallel_plan_puts_group_at_first_marked_position():
    items = ["s1", "p1", "s2", "p2", "s3"]
    assert parallel_plan(items, lambda x: x.startswith("p")) == [["s1"], ["p1", "p2"], ["s2"], ["s3"]]
    assert parallel_plan(["a", "b"], lambda x: False) == [["a"], ["b"]]


def test_merge_parallel_rules():
    m = merge_parallel([
        HookDecision(verb="modify", payload={"tool_args": {"a": 1}}, context="one"),
        HookDecision(verb="modify", payload={"tool_args": {"b": 2}}, context="two"),
    ])
    assert (m.verb, m.payload, m.context) == ("modify", {"tool_args": {"b": 2}}, "one\n\ntwo")
    d = merge_parallel([HookDecision(verb="interrupt", reason="i"), HookDecision(verb="deny", reason="x"),
                        HookDecision(verb="deny", reason="y")])
    assert (d.verb, d.reason) == ("deny", "x")
    assert merge_parallel([HookDecision(), HookDecision()]).verb == "allow"


def test_parallel_native_hooks_run_concurrently_and_contexts_concat():
    t0 = time.monotonic()
    out = _run([_py("a", _sleep_ctx("A"), parallel=True), _py("b", _sleep_ctx("B"), parallel=True)])
    assert time.monotonic() - t0 < 0.9 and out.context_text == "A\n\nB"


def test_parallel_group_any_deny_wins_and_stops_chain():
    ran: list[str] = []
    specs = [
        _py("m", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "x"}}), parallel=True),
        _py("d", lambda ctx: HookDecision(verb="deny", reason="no"), parallel=True),
        _py("after", lambda ctx: ran.append("after")),
    ]
    out = _run(specs)
    assert (out.verb, out.reason, out.decided_by) == ("deny", "no", "native") and ran == []


def test_parallel_group_last_modify_wins_not_folded():
    def slow_first(ctx):
        time.sleep(0.3)
        return HookDecision(verb="modify", payload={"tool_args": {"a": 1}})

    specs = [_py("first", slow_first, parallel=True),
             _py("second", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"b": 2}}), parallel=True)]
    args = _run(specs).context.tool_args
    assert args == {"command": "ls", "b": 2}


def test_group_runs_at_first_marked_position_and_sees_earlier_modify():
    seen: list[tuple[str, str]] = []

    def rec(name):
        def fn(ctx):
            seen.append((name, ctx.tool_args["command"]))
            return HookDecision()
        return fn

    specs = [
        _py("s1", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "s1"}})),
        _py("p1", rec("p1"), parallel=True),
        _py("s2", rec("s2")),
        _py("p2", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "p2"}}), parallel=True),
    ]
    _run(specs)
    assert seen[0] == ("p1", "s1") and seen[-1] == ("s2", "p2")


def test_unmarked_hooks_keep_sequential_folding_and_first_deny():
    ran: list[str] = []
    specs = [
        _py("a", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"a": 1}})),
        _py("b", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"b": 2}})),
    ]
    assert _run(specs).context.tool_args == {"command": "ls", "a": 1, "b": 2}
    specs = [_py("d", lambda ctx: HookDecision(verb="deny", reason="first")),
             _py("x", lambda ctx: ran.append("x"))]
    out = _run(specs)
    assert (out.verb, out.reason) == ("deny", "first") and ran == []


def test_parallel_code_hooks_merge():
    def slow(text):
        def fn(ctx):
            time.sleep(0.5)
            return HookDecision(context=text)
        return fn

    hooks = (Hook(HookEvent.pre_tool, fn=slow("C1"), parallel=True),
             Hook(HookEvent.pre_tool, fn=slow("C2"), parallel=True))
    t0 = time.monotonic()
    out = _run([], code_hooks=hooks)
    assert time.monotonic() - t0 < 0.9 and out.context_text == "C1\n\nC2"


def test_parallel_is_in_the_hooks_schema_and_yaml():
    assert "parallel" in HookSpec.model_json_schema()["properties"]
    cfg = HooksConfig(**{"hooks": [{"name": "n", "event": "pre_tool", "python": "x:y", "parallel": True}]})
    assert cfg.hooks[0].parallel is True and HookSpec(name="m", event="pre_tool", python="x:y").parallel is False
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_parallel.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'merge_parallel' from 'ziro.hooks.runner'`.
- [x] **Step 3: Implement** Decision 35. In `HookRunner.run`, the code-hook segment iterates `parallel_plan(matching_code_hooks, lambda h: h.parallel)` and the native segment `parallel_plan(self._registry.matching(event, ctx), lambda h: h.spec.parallel)`; a one-element step calls the hook as today; a multi-element step uses `_CC_POOL.submit` per hook (`run_code_hook(h, ctx)` / `h.invoke(ctx)`), `[f.result() for f in futures]` in declaration order, then `merge_parallel`. Then `uv run ziro schema --write` and include the regenerated schema files in the commit.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_parallel.py tests/test_hooks_runner_pr3.py tests/test_code_hooks.py tests/test_hooks.py tests/test_plugin_hook_gate.py tests/test_config_schemas.py -q -p no:cacheprovider` and `uv run ziro schema --check`. Expected: PASS, exit 0. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): opt-in parallel groups for YAML and code hooks (D100)` with the regenerated schemas (trailer).

### Task 9: Plugin hook surfacing through `CcHandler`

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_hook_specs`, new `_cc_hook_spec`, delete `_CC_TO_ZIRO_EVENT`), `packages/ziro-core/src/ziro/plugins/manifest.py` (`_hook_components`, PR 1's hook component builder)
- Test: `tests/test_plugin_hooks_cc.py` (new)

**Interfaces:**
- Consumes: PR 1 hook components (`payload["cc_event"]`, `["matcher"]`, `["command"]`, `["hook_type"]`, `["args"]`, `["timeout"]`, `["shell"]`, `["handler"]`), `Plugin.import_errors`.
- Produces:
  - In `manifest._hook_components` (function-local `from ziro.hooks.cc import cc_hook_grants, cc_hook_import_notes`): `grants=cc_hook_grants(h)` replaces PR 1's `shell_exec` grant; each of `cc_hook_import_notes(event, h)` is appended to the resolver's `errors` list when not already present (`_hook_components` gains a keyword-only `errors: list[str]` parameter that `_hooks` passes). The `handler` payload key is PR 1's and is not touched. No other change to PR 1 code.
  - `discovery._cc_hook_spec(plugin: Plugin, base: Path, cc_event: str, matcher: str, raw: Mapping[str, object], index: int, *, origin: str = "hooks") -> HookSpec | None`: `cc_handler(cc_event, raw, plugin_root=str(base))`; `None` when that is `None`; else `HookSpec(name=f"{ns}:{cc_event}:{index}" (origin "hooks") or f"{ns}:{origin}:{cc_event}:{index}", event=CC_EVENT_MAP[cc_event], matcher=matcher or "*", shell=h.command or h.url or h.tool or "cc", interpolate=False, use_bash=True, stdin="claude_code", env={"CLAUDE_PLUGIN_ROOT": str(base)}, on_error="allow", plugin_id=plugin.id, cc=h, timeout_s=effective_timeout(h))`.
  - `enabled_plugin_hook_specs(*, headless=False)`: same trust gate as today; for each hook component, raw = `payload.get("handler")` or the fallback dict of Decision 3; skip components whose spec is `None`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_hooks_cc.py
import json
import sys


def _plugin(root, name, hooks, manifest_hooks=None):
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    m = {"name": name, **({"hooks": manifest_hooks} if manifest_hooks else {})}
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(m), encoding="utf-8")
    if hooks:
        (d / "hooks").mkdir()
        (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    return d


def _load(tmp_path, monkeypatch):
    from ziro.plugins import discovery
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none",
                              enabled_state={})
    return discovery


def test_claude_mem_shape_maps_events_handlers_and_notes(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    hooks = {
        "TeammateIdle": [{"matcher": "*", "hooks": [{"type": "command", "command": "x"}]}],
        "SessionStart": [{"matcher": "startup|resume", "hooks": [
            {"type": "command", "command": "claude-mem", "args": ["start"], "timeout": 60, "async": True}]}],
        "PostToolUseFailure": [{"matcher": "*", "hooks": [{"type": "command", "command": "obs"}]}],
        "PostToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "sg", "if": "Bash(git*commit*)", "asyncRewake": True}]}],
        "Stop": [{"hooks": [{"type": "agent", "prompt": "p"}, {"type": "http", "url": "https://h/x"}]}],
    }
    d = _plugin(tmp_path / "plugins", "mem", hooks)
    disc = _load(tmp_path, monkeypatch)
    plugin = next(p for p in disc.get_registry().plugins() if p.name == "mem")
    assert "hook event TeammateIdle is not supported in Ziro" in plugin.import_errors
    assert "agent hooks are not run in Ziro; use a prompt hook for a model decision" in plugin.import_errors
    assert "asyncRewake is not supported in Ziro; the hook runs as async" in plugin.import_errors
    http = next(c for c in plugin.components if c.kind == "hook" and c.payload["handler"].get("type") == "http")
    assert [g.kind for g in http.grants] == ["network"]
    trust.record_plugin_trust(plugin.id, d)
    specs = {s.name: s for s in disc.enabled_plugin_hook_specs()}
    events = sorted((s.cc.cc_event, s.event.value) for s in specs.values())
    assert ("PostToolUseFailure", "post_tool") in events and ("Stop", "post_turn") in events
    assert not any(e == "TeammateIdle" for e, _ in events) and len(specs) == 4  # agent handler skipped
    start = next(s for s in specs.values() if s.cc.cc_event == "SessionStart")
    assert start.cc.args == ["start"] and start.cc.run_async and start.timeout_s == 60
    assert start.matcher == "startup|resume" and start.env["CLAUDE_PLUGIN_ROOT"] == str(d)


def test_manifest_inline_hooks_surface(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    d = _plugin(tmp_path / "plugins", "cave", None, manifest_hooks={"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": "node \"${CLAUDE_PLUGIN_ROOT}/t.js\"", "timeout": 5, "statusMessage": "Tracking"}]}]})
    disc = _load(tmp_path, monkeypatch)
    trust.record_plugin_trust(next(p.id for p in disc.get_registry().plugins() if p.name == "cave"), d)
    (spec,) = disc.enabled_plugin_hook_specs()
    assert spec.event.value == "pre_turn" and spec.cc.status_message == "Tracking" and spec.timeout_s == 5


def test_untrusted_and_headless_hooks_stay_inert(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    d = _plugin(tmp_path / "plugins", "mp", {"Stop": [{"hooks": [{"type": "command", "command": sys.executable}]}]})
    disc = _load(tmp_path, monkeypatch)
    assert disc.enabled_plugin_hook_specs() == []
    trust.record_plugin_trust(next(p.id for p in disc.get_registry().plugins()), d)
    assert disc.enabled_plugin_hook_specs(headless=True) == []
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert disc.enabled_plugin_hook_specs() == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_hooks_cc.py -q -p no:cacheprovider`. Expected: FAIL (`KeyError: 'handler'` or the missing import note assertion).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_hooks_cc.py tests/test_plugin_hooks.py tests/test_plugin_config_seams.py tests/test_plugins_import.py tests/test_plugin_trust_consent.py -q -p no:cacheprovider` plus PR 1's `tests/test_plugin_manifest.py`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): surface Claude Code hooks with full handler fields, grants and import notes` (trailer).

### Task 10: `HooksContextProvider`; `session_start`/`pre_turn` leave `agent_node`

**Files:**
- Modify: `packages/ziro-core/src/ziro/context/types.py` (`TurnContext` fields, `TurnBlocked`), `packages/ziro-core/src/ziro/context/node.py` (`make_context_node`), `packages/ziro-core/src/ziro/context/render.py` (`SECTION_TITLES["hooks"] = "Hook context"`), `packages/ziro-core/src/ziro/context/providers.py` (`HooksSnapshot`, `HooksContextProvider`), `packages/ziro-core/src/ziro/context/__init__.py` (export both and `TurnBlocked`), `packages/ziro-core/src/ziro/graph/state.py` (`HOOK_BLOCK_TAG = "ziro_hook_block"`), `packages/ziro-core/src/ziro/graph/nodes.py` (`make_agent_node.agent_node`: delete the `session_start` and `pre_turn` `runner.run` calls; `_hook_ctx` becomes `hook_context(ev, config, state=state, modes_config=modes_config, ...)`), `packages/ziro-core/src/ziro/graph/graph.py` (`build_graph`: providers list, `context` conditional edge)
- Test: `tests/test_hooks_context_provider.py` (new)

**Interfaces:**
- Produces:
  - `TurnContext` gains `messages: tuple[BaseMessage, ...] = ()`, `reset: bool = False`, `notices: list[str] = field(default_factory=list)`; `class TurnBlocked(Exception)` with `__init__(self, reason: str)` storing `.reason`.
  - Context node: passes `messages=tuple(messages)`, `reset=reset`; per provider `asyncio.wait_for(..., timeout=getattr(provider, "timeout_s", PROVIDER_TIMEOUT_S))`; a `TurnBlocked` result returns the refusal of Decision 19 (no pin update, no warning log); `turn.notices` non-empty adds `"turn_notices": list(state.get("turn_notices") or []) + turn.notices` to the output.
  - `HooksSnapshot(ContextSnapshot)` with `turn_text: str = ""` and the Decision 18 `diff`.
  - `HooksContextProvider(runner: HookRunner, modes_config: ModesConfig | None = None)`: `key = "hooks"`, `order = 15`, `timeout_s = None`; `snapshot` fires `session_start` (Decision 17, `event_data={"source": ...}`) when not yet fired for the thread or when `turn.reset`, registers `#` skill hooks (Task 14 adds this step), fires `pre_turn` (`event_data={"prompt": turn.user_message}`), raises `TurnBlocked(outcome.reason or "no reason given")` on `deny`/`interrupt`, appends all outcome notices to `turn.notices`, returns `None` when both texts are empty.
  - `build_graph`: `merge_providers([*builtin_providers(memory_provider_for(profile, store), modes_config), HooksContextProvider(runner, modes_config)], host_providers)`; replace `graph.add_edge("context", "agent")` with `graph.add_conditional_edges("context", _route_after_context, {"agent": "agent", END: END})`, where `_route_after_context(state)` returns `END` when the last message is an `AIMessage` with `additional_kwargs.get(HOOK_BLOCK_TAG)`, else `"agent"`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_context_provider.py
import sys
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage

from ziro.context.types import TurnBlocked, TurnContext
from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

calls: list = []


def _rec(ctx):
    calls.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context=f"{ctx.event.value}-ctx")


def _block(ctx):
    return HookDecision(verb="deny", reason="no secrets")


def _runner(fn="_rec", events=(HookEvent.session_start, HookEvent.pre_turn)):
    specs = [HookSpec(name=f"h{i}", event=e, python=f"{__name__}:{fn}") for i, e in enumerate(events)]
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))


def _turn(msgs, reset=False):
    prof = MagicMock(agent_id="a")
    return TurnContext(config={"configurable": {"thread_id": "t1"}}, profile=prof, user_message="hi",
                       todos=[], messages=tuple(msgs), reset=reset)


async def test_session_once_turn_text_every_turn_and_diff():
    from ziro.context.providers import HooksContextProvider
    calls.clear()
    p = HooksContextProvider(_runner())
    s1 = await p.snapshot(_turn([HumanMessage("hi")]))
    assert s1.text == "session_start-ctx\n\npre_turn-ctx" and s1.diff(None) == s1.text
    s2 = await p.snapshot(_turn([HumanMessage("hi"), AIMessage("yo"), HumanMessage("again")]))
    assert [c[0] for c in calls] == ["session_start", "pre_turn", "pre_turn"]
    assert calls[0][1] == {"source": "startup"} and calls[1][1] == {"prompt": "hi"}
    assert s2.version != s1.version and s2.diff(s1) == "pre_turn-ctx"


async def test_compact_reset_refires_session_start():
    from ziro.context.providers import HooksContextProvider
    calls.clear()
    p = HooksContextProvider(_runner())
    await p.snapshot(_turn([HumanMessage("hi")]))
    await p.snapshot(_turn([HumanMessage("hi"), AIMessage("a"), HumanMessage("b")], reset=True))
    assert [c[1].get("source") for c in calls if c[0] == "session_start"] == ["startup", "compact"]


async def test_resume_source_when_history_has_ai():
    from ziro.context.providers import HooksContextProvider
    calls.clear()
    await HooksContextProvider(_runner()).snapshot(_turn([HumanMessage("a"), AIMessage("b"), HumanMessage("c")]))
    assert calls[0][1] == {"source": "resume"}


async def test_block_raises_turn_blocked():
    from ziro.context.providers import HooksContextProvider
    p = HooksContextProvider(_runner("_block", (HookEvent.pre_turn,)))
    try:
        await p.snapshot(_turn([HumanMessage("hi")]))
    except TurnBlocked as exc:
        assert exc.reason == "no secrets"
    else:
        raise AssertionError("expected TurnBlocked")


def _graph(hooks):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage("ok")
    g = build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(AgentSpec(hooks=HooksConfig(hooks=hooks))))
    return g, llm


async def test_pre_turn_block_ends_turn_without_model_call():
    g, llm = _graph([HookSpec(name="b", event=HookEvent.pre_turn, python=f"{__name__}:_block")])
    out = await g.ainvoke({"messages": [HumanMessage("hi")]}, {"configurable": {"thread_id": "tb", "user_id": "u"}})
    assert llm.invoke.call_count == 0
    assert out["messages"][-1].content == "Prompt blocked by hook: no secrets"


async def test_session_start_and_pre_turn_fire_once():
    calls.clear()
    g, llm = _graph([HookSpec(name="s", event=HookEvent.session_start, python=f"{__name__}:_rec"),
                     HookSpec(name="p", event=HookEvent.pre_turn, python=f"{__name__}:_rec")])
    cfg = {"configurable": {"thread_id": "tf", "user_id": "u"}}
    await g.ainvoke({"messages": [HumanMessage("one")]}, cfg)
    await g.ainvoke({"messages": [HumanMessage("two")]}, cfg)
    assert [c[0] for c in calls] == ["session_start", "pre_turn", "pre_turn"]
    sent = llm.invoke.call_args[0][0]
    assert any("pre_turn-ctx" in str(m.content) for m in sent)


async def test_hooks_provider_writes_nothing_to_stdio(capfd):
    g, _ = _graph([HookSpec(name="s", event=HookEvent.session_start, python=f"{__name__}:_rec")])
    await g.ainvoke({"messages": [HumanMessage("x")]}, {"configurable": {"thread_id": "tq", "user_id": "u"}})
    c = capfd.readouterr()
    assert "session_start-ctx" not in c.out + c.err
```

- [ ] **Step 2: Run** `uv run pytest tests/test_hooks_context_provider.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'TurnBlocked'`.
- [ ] **Step 3: Implement** the interfaces above.
- [ ] **Step 4: Run** `uv run pytest tests/test_hooks_context_provider.py tests/test_context_node.py tests/test_context_graph.py tests/test_context_providers.py tests/test_context_types.py tests/test_context_exports.py tests/test_hooks.py tests/test_nodes.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider`. Expected: PASS. (`tests/test_context_exports.py` covers transcript saving and does not pin `ziro.context.__all__`, so the three new exports need no test edit.) `uv run mypy .`: `Success`.
- [ ] **Step 5: Commit** `feat(context): hooks context provider fires SessionStart and UserPromptSubmit before the model` (trailer).

### Task 11: Tool node: `pre_tool`, `post_tool` (success and failure), `permission_request`

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`make_dynamic_tool_node.dynamic_tool_node`)
- Test: `tests/test_hooks_tool_node_pr3.py` (new)

**Interfaces:**
- Produces (all hook calls `await _runner.arun(...)`, contexts from `hook_context(event, config, state=state, modes_config=_modes_config, tool_name=name, qualified_name=qname, tool_source=tool_source, tool_args=args, tool_use_id=call_id, ...)`):
  - F06 `ask` branch, before `request_permission`: fire `permission_request`; `deny` gives the error `ToolMessage` `Tool '<qname>' was denied by a permission hook (<reason>).` and `continue`; `modify` replaces `args` from `outcome.context.tool_args`; `(outcome.payload or {}).get("behavior") == "allow"` and `git_kind != "destructive"` sets `approved = True` without calling `request_permission` and skips grant persistence; otherwise today's prompt.
  - `pre_tool`: outcome `interrupt` with `(outcome.payload or {}).get("hitl") is True` calls `request_permission(qname, redact_args(args), reason=f"A plugin hook asks to confirm: {outcome.reason or qname}", options=["allow", "deny"])`; not approved gives today's not-approved `ToolMessage`; other `interrupt` keeps today's degrade. Keep `pre_context = outcome.context_text`.
  - Exception branch: after logging, fire `post_tool` with `tool_error=True`, `tool_result=str(exc)`; its context is appended to the error `ToolMessage`.
  - Success: `post_tool` as today plus `post_context = post.context_text`; the plain `ToolMessage` text becomes `_cap_tool_text(...)` + `"\n\n" + pre_context` and/or `"\n\n" + post_context` when non-empty.
  - Every outcome's `notices` collect into `notices`; when non-empty, `state_update["turn_notices"] = list(state.get("turn_notices") or []) + notices`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_tool_node_pr3.py
import sys
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec


def _tool(name="spy", fail=False):
    def fn(query: str = "") -> str:
        if fail:
            raise RuntimeError("kaput")
        return f"ran {query}"
    return StructuredTool.from_function(fn, name=name, description="d")


def _runner(**fns):
    specs = [HookSpec(name=k, event=HookEvent(k.rsplit("_", 1)[0]), python=f"{__name__}:{v}") for k, v in fns.items()]
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))


def _ai(args=None):
    return AIMessage("", tool_calls=[{"name": "spy", "args": args or {"query": "q"}, "id": "1"}])


async def _run(node, cfg=None):
    return await node({"messages": [_ai()], "active_tools": []}, cfg or {"configurable": {"user_id": "u", "thread_id": "t"}})


_pre_ctx = lambda ctx: HookDecision(context="PRE NOTE", notices=["hello user"])
_post_ctx = lambda ctx: HookDecision(context="POST NOTE")
_post_seen: list = []
_post_rec = lambda ctx: (_post_seen.append((ctx.tool_error, ctx.tool_result)), HookDecision())[1]


async def test_pre_and_post_context_appended_and_notice():
    from ziro.graph.nodes import make_dynamic_tool_node
    node = make_dynamic_tool_node([_tool()], [], MagicMock(get=lambda n: []),
                                  runner=_runner(pre_tool_a="_pre_ctx", post_tool_b="_post_ctx"))
    out = await _run(node)  # a notice makes a state update, so the node returns a Command
    assert out.update["messages"][0].content == "ran q\n\nPRE NOTE\n\nPOST NOTE"
    assert out.update["turn_notices"] == ["hello user"]


async def test_exception_post_tool_skips_native_hooks():
    from ziro.graph.nodes import make_dynamic_tool_node
    _post_seen.clear()
    native = HookSpec(name="post_tool_n", event=HookEvent.post_tool, python=f"{__name__}:_post_rec")
    node = make_dynamic_tool_node([_tool(fail=True)], [], MagicMock(get=lambda n: []),
                                  runner=HookRunner(HookRegistry.from_config(HooksConfig(hooks=[native]))))
    out = await _run(node)
    assert out["messages"][0].status == "error" and _post_seen == []  # native never sees failures


_hitl = lambda ctx: HookDecision(verb="interrupt", reason="sure?", payload={"hitl": True})


async def test_pre_tool_ask_raises_real_hitl(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.graph.nodes import make_dynamic_tool_node
    asked = []
    monkeypatch.setattr(I, "interrupt", lambda payload: (asked.append(payload), {"action": "deny"})[1])
    node = make_dynamic_tool_node([_tool()], [], MagicMock(get=lambda n: []), runner=_runner(pre_tool_a="_hitl"))
    out = await _run(node)
    assert asked and "A plugin hook asks to confirm: sure?" == asked[0]["reason"]
    assert "was not approved" in out["messages"][0].content


_approve = lambda ctx: HookDecision(payload={"behavior": "allow"})
_perm_deny = lambda ctx: HookDecision(verb="deny", reason="hook says no")


def _ask_policy():
    from ziro.permissions.models import PermissionPolicy
    return PermissionPolicy(default_action="ask", dangerous_default_deny=[])


async def test_permission_request_allow_skips_prompt_but_not_policy_deny(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.permissions.models import PermissionPolicy
    monkeypatch.setattr(I, "interrupt", lambda payload: (_ for _ in ()).throw(AssertionError("prompted")))
    node = make_dynamic_tool_node([_tool()], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None,
                                                           source_of=lambda q: "local"),
                                  runner=_runner(permission_request_a="_approve"), permission_policy=_ask_policy())
    assert (await _run(node))["messages"][0].content == "ran q"
    deny_policy = PermissionPolicy(default_action="deny", dangerous_default_deny=[])
    node = make_dynamic_tool_node([_tool()], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None,
                                                           source_of=lambda q: "local"),
                                  runner=_runner(permission_request_a="_approve"), permission_policy=deny_policy)
    assert "not permitted by policy" in (await _run(node))["messages"][0].content


async def test_permission_request_deny_answers_no(monkeypatch):
    from ziro.graph.nodes import make_dynamic_tool_node
    node = make_dynamic_tool_node([_tool()], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None,
                                                           source_of=lambda q: "local"),
                                  runner=_runner(permission_request_a="_perm_deny"), permission_policy=_ask_policy())
    assert "denied by a permission hook (hook says no)" in (await _run(node))["messages"][0].content


async def test_permission_request_cannot_approve_destructive_git(monkeypatch):
    import ziro.graph.interrupts as I
    import ziro.permissions.git as G
    from ziro.graph.nodes import make_dynamic_tool_node
    asked = []
    monkeypatch.setattr(I, "interrupt", lambda payload: (asked.append(payload), {"action": "deny"})[1])
    monkeypatch.setattr(G, "classify_git", lambda *a, **k: "destructive")
    monkeypatch.setattr(G, "change_summary", lambda *a, **k: "")
    shell = StructuredTool.from_function(lambda command="": "ran", name="run_shell", description="d")
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: "shell:run_shell", source_of=lambda q: "local")
    from ziro.permissions.models import PermissionPolicy
    node = make_dynamic_tool_node([shell], [], reg, runner=_runner(permission_request_a="_approve"),
                                  permission_policy=PermissionPolicy(default_action="allow", dangerous_default_deny=[]))
    state = {"messages": [AIMessage("", tool_calls=[{"name": "run_shell", "args": {"command": "git reset --hard"}, "id": "1"}])],
             "active_tools": []}
    await node(state, {"configurable": {"user_id": "u", "thread_id": "t"}})
    assert asked  # the human was still asked
```

The fixture shape matches the code (verified 2026-10-18): `make_dynamic_tool_node` reads `registry.get`, `registry.resolve_qualified_name` and `registry.source_of`, which the `MagicMock` registry exposes; `PermissionPolicy` fields are `enabled`, `default_action`, `deny`, `ask`, `allow`, `dangerous_default_deny`. The policy for `test_permission_request_cannot_approve_destructive_git` is `allow` so the git overlay produces the ask.

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_tool_node_pr3.py -q -p no:cacheprovider`. Expected: FAIL (`assert 'ran q' == 'ran q\n\nPRE NOTE\n\nPOST NOTE'`).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_tool_node_pr3.py tests/test_hooks.py tests/test_permissions.py tests/test_git_guard.py tests/test_nodes.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): PreToolUse ask, PostToolUseFailure, PermissionRequest and hook context on tool results` (trailer).

### Task 12: Stop continuation before `output_guard` and `memory_post`

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/state.py` (`STOP_CONTINUE_TAG = "ziro_stop_continue"` in `_SYNTHETIC_HUMAN_TAGS`), `packages/ziro-core/src/ziro/graph/nodes.py` (`agent_node` post_turn branch; helper `_stop_hook_active(messages) -> bool`), `packages/ziro-core/src/ziro/graph/graph.py` (`_make_agent_router`: a last message that is a human with `STOP_CONTINUE_TAG` returns `"agent"`, checked first; `agent_paths["agent"] = "agent"`)
- Test: `tests/test_hooks_stop_continue.py` (new)

**Interfaces:**
- Produces: `agent_node` fires `post_turn` with `event_data={"stop_hook_active": _stop_hook_active(state["messages"])}`; on `deny` returns `{"messages": [response, HumanMessage(text, additional_kwargs={STOP_CONTINUE_TAG: True})]}` (Decision 20 text; fallback `A Stop hook asked you to continue.`), plus notices into `turn_notices`; on other verbs notices only.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_stop_continue.py
import sys
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage

from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

_seen: list = []


def _stop_once(ctx):
    _seen.append(ctx.event_data.get("stop_hook_active"))
    return HookDecision(verb="deny", reason="run the tests") if len(_seen) == 1 else HookDecision()


async def test_stop_block_continues_and_memory_post_runs_once(monkeypatch):
    import ziro.graph.graph as G
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    _seen.clear()
    posts = []

    def memory_post(state, config):
        posts.append(len(state["messages"]))
        return {}

    monkeypatch.setattr(G, "_build_memory_post_node", lambda *a, **k: (memory_post, None))
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = [AIMessage("first"), AIMessage("second")]
    hooks = HooksConfig(hooks=[HookSpec(name="s", event=HookEvent.post_turn, python=f"{__name__}:_stop_once")])
    g = G.build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(AgentSpec(hooks=hooks)))
    out = await g.ainvoke({"messages": [HumanMessage("go")]}, {"configurable": {"thread_id": "ts", "user_id": "u"}})
    assert _seen == [False, True]
    assert llm.invoke.call_count == 2 and posts and len(posts) == 1
    cont = [m for m in out["messages"] if m.additional_kwargs.get("ziro_stop_continue")]
    assert len(cont) == 1 and cont[0].content == "run the tests"
    from ziro.graph.state import collect_turn_reply
    assert collect_turn_reply(out["messages"]) == "first\n\nsecond"
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_stop_continue.py -q -p no:cacheprovider`. Expected: FAIL (`assert [False] == [False, True]`).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_stop_continue.py tests/test_hooks.py tests/test_graph_router.py tests/test_context_graph.py tests/test_memory_extract_graph.py tests/test_memory_extract_drain.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): Stop hook continuation loops back to the agent before memory_post` (trailer).

### Task 13: Compaction, subagents and the HITL notification

**Files:**
- Modify: `packages/ziro-core/src/ziro/compaction/node.py` (`compaction_node`), `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent`, `MAX_SUBAGENT_STOP_CONTINUATIONS = 10`), `packages/ziro-core/src/ziro/graph/interrupts.py` (`_fire_notification`)
- Test: `tests/test_hooks_lifecycle_sites.py` (new)

**Interfaces:**
- Produces:
  - `compaction_node`: `pre_compact` through `hook_context(..., state=state, tool_result={"drop_count": n}, event_data={"trigger": "auto"})` (Task 19b adds the `manual` trigger for `/compact`); `deny` returns `{}` (logged `logger.info("compaction skipped by a PreCompact hook: {}", reason)`); after the summary, `post_compact` with `event_data={"trigger": "auto", "compact_summary": new_summary}`; notices from both into the return dict's `turn_notices`.
  - `run_subagent`: before the candidate loop, `subagent_start` (`tool_name=agent_id`, `event_data={"agent_id": run_id, "agent_type": agent_id}`), context appended to `task`. Child configurable adds `"parent_thread_id": parent_thread`, `"event_channel"` when the parent's is not `None`, `"reasoning_effort"` when the resolved effort is truthy. After each child `ainvoke`: `subagent_stop` (`tool_name=agent_id`, `tool_result={"run_id": run_id, "status": "completed"}`, `event_data={"agent_id": run_id, "agent_type": agent_id, "stop_hook_active": n > 0}`) through `await spawn_ctx.runner.arun(...)` inside the existing `try/except`; `deny` and `n < 10` re-invokes the same child graph and config with `HumanMessage(reason[ + "\n\n" + context], additional_kwargs={STOP_CONTINUE_TAG: True})` (an exception there ends the loop with `logger.warning`); then `_extract_handoff`/`_persist_transcript` on the final messages.
  - `_fire_notification`: config from `langgraph.config.get_config()` (`{}` on `RuntimeError`); `hook_context(HookEvent.notification, config, tool_result={"kind": kind, "reason": req.reason}, event_data={"message": req.reason, "notification_type": <Decision 21>})`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_lifecycle_sites.py
import asyncio
import sys

from langchain_core.messages import AIMessage, HumanMessage

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

_ev: list = []


def _deny(ctx):
    _ev.append(ctx.event.value)
    return HookDecision(verb="deny", reason="keep it")


def _rec(ctx):
    _ev.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context="extra brief") if ctx.event is HookEvent.subagent_start else HookDecision()


def _runner(*pairs):
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name=f"h{i}", event=e, python=f"{__name__}:{fn}") for i, (e, fn) in enumerate(pairs)])))


def test_pre_compact_deny_skips_compaction(monkeypatch):
    import tests.test_compaction as tc
    _ev.clear()
    node, state, cfg = tc.firing_compaction_fixture(runner=_runner((HookEvent.pre_compact, "_deny")))
    assert node(state, cfg) == {} and _ev == ["pre_compact"]


def test_post_compact_fires_with_auto_trigger():
    import tests.test_compaction as tc
    _ev.clear()
    node, state, cfg = tc.firing_compaction_fixture(runner=_runner((HookEvent.post_compact, "_rec")))
    out = node(state, cfg)
    assert out["context_reset"] is True and _ev[0][0] == "post_compact" and _ev[0][1]["trigger"] == "auto"


def test_subagent_start_context_and_stop_continuation(monkeypatch):
    from tests.test_hooks_subagent_stop import _FakeChildGraph
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import SpawnContext, run_subagent
    from ziro.tools.registry import ToolRegistry
    inputs = []

    class Child(_FakeChildGraph):
        async def ainvoke(self, inp, cfg):
            inputs.append((inp["messages"][0].content, dict(cfg["configurable"])))
            return {"messages": [HumanMessage("t"), AIMessage(f"done {len(inputs)}")]}

    stops = iter([HookDecision(verb="deny", reason="again"), HookDecision()])
    setattr(sys.modules[__name__], "_stop", lambda ctx: next(stops))
    runner = _runner((HookEvent.subagent_start, "_rec"), (HookEvent.subagent_stop, "_stop"))
    for path, val in [("get_child_graph", lambda *a, **k: Child()), ("resolve_parent_rights", lambda *a, **k: set()),
                      ("_is_allowed_child", lambda *a, **k: True), ("_persist_transcript", lambda *a, **k: None),
                      ("resolve_subagent_run_config", lambda *a, **k: (["m/ok"], "high")),
                      ("get_subagent_profile", lambda aid: type("P", (), {"skills": [], "model": None, "reasoning_effort": None})())]:
        monkeypatch.setattr(f"ziro.subagents.orchestrator.{path}", val)
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=ToolRegistry(), parent_core=[], runner=runner)
    ch = object()
    cfg = {"configurable": {"thread_id": "p1", "provider": "openrouter", "user_id": "u", "agent_id": "parent",
                            "event_channel": ch}}
    res = asyncio.run(run_subagent("scout", "do it", state={}, config=cfg, spawn_ctx=ctx, policy=SpawnPolicy()))
    assert res.status == "completed" and len(inputs) == 2
    assert inputs[0][0] == "do it\n\nextra brief" and inputs[1][0] == "again"
    child = inputs[0][1]
    assert child["parent_thread_id"] == "p1" and child["event_channel"] is ch and child["reasoning_effort"] == "high"
    assert ("subagent_start", {"agent_id": res.run_id, "agent_type": "scout"}) in _ev


def test_notification_carries_type_and_message(monkeypatch):
    import ziro.graph.interrupts as I
    _ev.clear()
    monkeypatch.setattr(I, "interrupt", lambda payload: {"action": "allow"})
    I.set_interrupt_hook_runner(_runner((HookEvent.notification, "_rec")))
    try:
        I.request_permission("shell:run_shell", {"command": "ls"})
    finally:
        I.set_interrupt_hook_runner(None)
    assert _ev[0][1]["notification_type"] == "permission_prompt" and "shell:run_shell" in _ev[0][1]["message"]
```

`firing_compaction_fixture(runner=None) -> (node, state, cfg)` does not exist yet: add it to `tests/test_compaction.py` as a module-level helper built from that file's existing firing setup (the fixture `tests/test_compaction.py` already uses to make `compaction_node` fire; `grep -n "make_compaction_node(" tests/test_compaction.py` shows it), returning the node built with `runner=runner`, the over-trigger state and a config with `thread_id`. Existing tests in that file stay unchanged.

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_lifecycle_sites.py -q -p no:cacheprovider`. Expected: FAIL (`AttributeError: module 'tests.test_compaction' has no attribute 'firing_compaction_fixture'` until the helper is added; after adding it, the PreCompact assertion fails because compaction still runs).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_lifecycle_sites.py tests/test_compaction.py tests/test_hooks_precompact.py tests/test_hooks_subagent_stop.py tests/test_hooks_notification.py tests/test_subagents.py tests/test_subagent_failover.py tests/test_background_subagents.py tests/test_interrupts.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): PreCompact block, PostCompact, SubagentStart context, SubagentStop continuation, typed Notification` (trailer).

### Task 14: Skill hooks (D35)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`plugin_skill_hook_specs`), `packages/ziro-core/src/ziro/hooks/runner.py` (`HookRunner.register_skill_hooks`), `packages/ziro-core/src/ziro/graph/nodes.py` (`dynamic_tool_node`: after a successful call whose `qname` ends with `:load_skill_ref`), `packages/ziro-core/src/ziro/context/providers.py` (`HooksContextProvider.snapshot`: before `pre_turn`, the `ziro_plugin_command` check)
- Test: `tests/test_skill_hooks.py` (new)

**Interfaces:**
- Consumes: skill components' `payload["hooks"]` (PR 2; the CC event map shape `{Event: [{"matcher": ..., "hooks": [handler, ...]}]}`), `discovery.plugin_skill_owners()`, `active_ids_from_configurable`.
- Produces:
  - `discovery.plugin_skill_hook_specs(*, skill_id: str | None = None, command_name: str | None = None, active_ids: set[str], headless: bool) -> tuple[str, list[HookSpec]] | None`: finds the skill component (by `skill_id` through `plugin_skill_owners()` and `comp.payload.get("skill_id") == skill_id` (PR 1 payload key), else `comp.name == skill_id`; by `command_name` when `command_name.lower()` equals `f"{ns}:{comp.name.lower()}"` or `comp.name.lower()`); `None` when not found, the plugin is not in `active_ids`, or `trust.plugin_dangerous_allowed` is false; else `(f"{plugin.id}:{comp.name}", specs)` built with `_cc_hook_spec(..., origin=f"skill-{comp.name}")` for every handler under a `CC_EVENT_MAP` event.
  - `HookRunner.register_skill_hooks(configurable: Mapping[str, object], *, skill_id: str | None = None, command_name: str | None = None) -> int`: no-op (0) unless `self.top_level` and a thread id exists; calls `plugin_skill_hook_specs(..., active_ids=active_ids_from_configurable(configurable), headless=self.headless)`; `mark_skill_registered(thread, key)` true then `add_thread_hooks(thread, specs)`. Never raises (logs).
  - Tool node: `_runner.register_skill_hooks(config["configurable"], skill_id=str(args.get("skill_name") or ""))` (via `asyncio.to_thread`) after a successful `load_skill_ref` call.
  - Provider: the last non-synthetic human message in `turn.messages` with `additional_kwargs.get("ziro_plugin_command")` calls `register_skill_hooks(turn.config["configurable"], command_name=<tag>)` (via `asyncio.to_thread`) before `pre_turn` fires, so a skill's `UserPromptSubmit` hook runs on its own `#` turn.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_skill_hooks.py
import json
import sys

from langchain_core.messages import HumanMessage

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookEvent, HooksConfig, hook_context
from ziro.hooks.registry import thread_hooks


def _skill_plugin(root, script):
    d = root / "sk"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "sk"}', encoding="utf-8")
    (d / "skills" / "lint").mkdir(parents=True)
    fm = {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": sys.executable, "args": [str(script)],
                                           "once": True}]}]}
    (d / "skills" / "lint" / "SKILL.md").write_text(
        "---\nname: lint\ndescription: d\nhooks: " + json.dumps(fm) + "\n---\nbody\n", encoding="utf-8")
    return d


def _setup(tmp_path, monkeypatch, trusted=True):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    from ziro.plugins import discovery
    script = tmp_path / "h.py"
    script.write_text("print('skill context')\n", encoding="utf-8")
    d = _skill_plugin(tmp_path / "plugins", script)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none", enabled_state={})
    pid = next(p.id for p in discovery.get_registry().plugins())
    if trusted:
        trust.record_plugin_trust(pid, d)
    runner = HookRunner(HookRegistry.from_config(HooksConfig()), top_level=True)
    cfg = {"thread_id": "ts1", "plugin_active_ids": [pid]}
    return runner, cfg


def test_first_load_registers_once_hook(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 1
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 0
    out = runner.run(HookEvent.pre_turn, hook_context(HookEvent.pre_turn, {"configurable": cfg}))
    assert out.context_text == "skill context" and thread_hooks("ts1") == []


def test_hash_command_tag_registers(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    assert runner.register_skill_hooks(cfg, command_name="sk:lint") == 1


def test_skill_hooks_inert_when_untrusted(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch, trusted=False)
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 0


def test_child_runner_never_registers(tmp_path, monkeypatch):
    _, cfg = _setup(tmp_path, monkeypatch)
    child = HookRunner(HookRegistry.from_config(HooksConfig()), top_level=False)
    assert child.register_skill_hooks(cfg, skill_id="lint") == 0
```

The SKILL.md frontmatter puts `hooks` as an inline JSON map (valid YAML flow style), which PR 2's frontmatter parser stores on the component as `payload["hooks"]`. Reuse the autouse fixture that clears `registry._THREAD_HOOKS` and `registry._THREAD_SKILLS` (copy it from Task 6's test module).

- [x] **Step 2: Run** `uv run pytest tests/test_skill_hooks.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: 'HookRunner' object has no attribute 'register_skill_hooks'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_skill_hooks.py tests/test_hooks_context_provider.py tests/test_hooks_tool_node_pr3.py tests/test_plugin_skill_scope.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): skill hooks register on first skill run, once removal, trust-gated` (trailer).

### Task 15: Tool-node events: `PermissionDenied`, `PostToolBatch`, `TaskCreated`, `TaskCompleted` (D78)

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`make_dynamic_tool_node.dynamic_tool_node`; new module helpers `_batch_records`, `_apply_task_hooks`), `packages/ziro-core/src/ziro/graph/graph.py` (`build_graph`: the `tools` edges gain the hook-block route)
- Test: `tests/test_hooks_tool_round_d78.py` (new)

**Interfaces:**
- Consumes: Task 1 members, Task 2 `cc_tool_name`, PR 2 `cc_tool_input`, Task 10 `HOOK_BLOCK_TAG`, `ziro.tasks.reducer.ReplaceTodos`.
- Produces:
  - **PermissionDenied** (seam: the F06 `if decision.action == "deny":` branch, which covers Ziro's permission policy and the mode overlay; never the "not active" path, a hook block, or a human answering no): before appending the denial `ToolMessage`, `pd = await _runner.arun(HookEvent.permission_denied, hook_context(HookEvent.permission_denied, config, state=state, modes_config=_modes_config, tool_name=name, qualified_name=qname, tool_source=tool_source, tool_args=args, tool_use_id=call_id, event_data={"reason": decision.reason, **({"mcp_server": qname.rsplit(":", 1)[0]} if tool_source == "mcp" else {})}))`. When `(pd.payload or {}).get("retry") is True` the denial text gains ` The hook allows a retry of this call.`; the denial stands. Stdin: the common tool fields (`tool_name`, `tool_input`, `tool_use_id`) plus `reason` and, for MCP tools, `mcp_server`. Matcher: the CC tool name.
  - **PostToolBatch** (seam: after the `for tc in last.tool_calls` loop, before the media follow-up and the return): `_batch_records(last.tool_calls, out_messages, registry) -> list[dict[str, object]]` builds one `{"tool_name": cc_tool_name(qname, source) or qname, "tool_input": cc_tool_input(qname, args), "tool_use_id": id, "tool_response": <text of that call's ToolMessage in out_messages, else "">}` per call. When non-empty, `b = await _runner.arun(HookEvent.post_tool_batch, hook_context(HookEvent.post_tool_batch, config, state=state, modes_config=_modes_config, event_data={"tool_calls": records}))`. `b.context_text` is appended once to the last `ToolMessage` of the round as `"\n\n" + text` (the model sees it on its next call). `b.verb in ("deny", "interrupt")` appends `AIMessage(f"Turn stopped by hook: {b.reason or 'no reason given'}", additional_kwargs={HOOK_BLOCK_TAG: True})` and the notice `Turn stopped by a PostToolBatch hook: <reason>` to `turn_notices`. No matcher.
  - `build_graph`: both `tools` branches (with and without the compaction check) first test `_route_after_tools(state)`: `END` when the last message is an `AIMessage` with `additional_kwargs.get(HOOK_BLOCK_TAG)`, so a batch block never reaches the next model call.
  - **TaskCreated / TaskCompleted** (seam: the `isinstance(result, Command)` branch, before the update is merged, when `qname` is `tasks:write_todos` or `tasks:update_todo`): `result = await _apply_task_hooks(_runner, result, prev=state.get("todos") or [], qname=qname, config=config, state=state, modes_config=_modes_config)`. Created items: for `write_todos`, every item of the `ReplaceTodos` list whose `id` is not in `prev`. Completed items: every item of the update (the `ReplaceTodos` list or the `update_todo` patch list) whose `status` is `"done"` (Ziro's completed status) while the previous status of that id was not `"done"` (an item created as `"done"` fires both events, created first). Per item: `hook_context(event, config, state=state, modes_config=_modes_config, event_data={"task_id": id, "task_subject": content})` (`task_description` is omitted: Ziro todo items have no description field; `agent_id` comes from the common stdin fields inside subagents). A `deny` on `task_created` drops the item from the `ReplaceTodos` list; a `deny` on `task_completed` restores the previous status (or `"pending"` for a new item). Each refusal appends `\nTask "<content>" was rejected by a hook: <reason>` or `\nTask <id> was kept incomplete by a hook: <reason>` to the Command's ack `ToolMessage`. No matcher; `continue: false` is ignored (Task 3).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_tool_round_d78.py
import sys
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []


def _rec(ctx):
    seen.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision()


def _retry(ctx):
    seen.append(ctx.event_data.get("reason"))
    return HookDecision(verb="modify", payload={"retry": True})


def _block(ctx):
    return HookDecision(verb="deny", reason="enough")


def _runner(**fns):
    specs = [HookSpec(name=k, event=HookEvent(k.rsplit("__", 1)[0]), python=f"{__name__}:{v}") for k, v in fns.items()]
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))


def _tool(name="spy"):
    return StructuredTool.from_function(lambda query="": f"ran {query}", name=name, description="d")


def _reg():
    return MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None, source_of=lambda q: "local")


def _state(*calls):
    return {"messages": [AIMessage("", tool_calls=[{"name": n, "args": a, "id": i} for n, a, i in calls])],
            "active_tools": []}


CFG = {"configurable": {"user_id": "u", "thread_id": "t"}}


async def test_permission_denied_fires_on_policy_deny_and_retry_hint():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.permissions.models import PermissionPolicy

    seen.clear()
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(permission_denied__a="_retry"),
                                  permission_policy=PermissionPolicy(default_action="deny", dangerous_default_deny=[]))
    out = await node(_state(("spy", {"query": "q"}, "1")), CFG)
    msg = out["messages"][0].content
    assert "not permitted by policy" in msg and msg.endswith("The hook allows a retry of this call.")
    assert seen and seen[0]


async def test_post_tool_batch_once_per_round_with_all_calls():
    from ziro.graph.nodes import make_dynamic_tool_node

    seen.clear()
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(post_tool_batch__a="_rec"))
    await node(_state(("spy", {"query": "a"}, "1"), ("spy", {"query": "b"}, "2")), CFG)
    (ev, data), = seen
    assert ev == "post_tool_batch"
    assert [(c["tool_use_id"], c["tool_response"]) for c in data["tool_calls"]] == [("1", "ran a"), ("2", "ran b")]


async def test_post_tool_batch_block_ends_turn():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.graph.state import HOOK_BLOCK_TAG

    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(post_tool_batch__a="_block"))
    out = await node(_state(("spy", {"query": "a"}, "1")), CFG)
    last = out.update["messages"][-1]
    assert last.additional_kwargs.get(HOOK_BLOCK_TAG) and "enough" in last.content
    assert out.update["turn_notices"] == ["Turn stopped by a PostToolBatch hook: enough"]


async def test_task_created_block_drops_item_and_completed_block_keeps_status():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tasks.tools import make_todo_tools

    write, update = make_todo_tools()
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: f"tasks:{n}", source_of=lambda q: "local")
    node = make_dynamic_tool_node([write, update], [], reg, runner=_runner(task_created__a="_block"))
    out = await node(_state(("write_todos", {"todos": [{"content": "A"}]}, "1")), CFG)
    assert out.update["todos"].todos == []
    assert 'Task "A" was rejected by a hook: enough' in out.update["messages"][0].content

    node = make_dynamic_tool_node([write, update], [], reg, runner=_runner(task_completed__a="_block"))
    st = _state(("update_todo", {"id": "t1", "status": "done"}, "2"))
    st["todos"] = [{"id": "t1", "content": "A", "status": "in_progress"}]
    out = await node(st, CFG)
    assert out.update["todos"] == [{"id": "t1", "status": "in_progress"}]
    assert "Task t1 was kept incomplete by a hook: enough" in out.update["messages"][0].content
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_tool_round_d78.py -q -p no:cacheprovider`. Expected: FAIL (`AssertionError` on the missing retry sentence; `seen == []` for the batch; no `HOOK_BLOCK_TAG` message; the rejected todo is still in the update).
- [x] **Step 3: Implement** the interfaces above. Hook specs in the test use the `<event>__<suffix>` name convention only to pick the event.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_tool_round_d78.py tests/test_hooks_tool_node_pr3.py tests/test_nodes.py tests/test_graph_router.py tests/test_tasks*.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): PermissionDenied, PostToolBatch, TaskCreated and TaskCompleted at the tool node (D78)` (trailer).

### Task 16: `StopFailure` (D78)

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/cc.py` (`cc_failure_type`), `packages/ziro-core/src/ziro/graph/nodes.py` (`make_agent_node.agent_node`, new helper `_fire_stop_failure`)
- Test: `tests/test_hooks_stop_failure.py` (new)

**Interfaces:**
- Produces:
  - `cc_failure_type(exc: BaseException | None, *, finish_reason: str = "") -> str`: status = `getattr(exc, "status_code", None)` or `getattr(getattr(exc, "response", None), "status_code", None)`; `429` -> `rate_limit`; `529` or `"overloaded"` in `str(exc).lower()` -> `overloaded`; `401`/`403` -> `authentication_failed`; `400` -> `invalid_request`; `404` -> `model_not_found`; `500..599` -> `server_error`; `finish_reason == "length"` -> `max_output_tokens`; else `unknown`.
  - Seam: `agent_node`'s model-call block (`for attempt in range(len(_RETURNED_FAILURE_BACKOFF_S) + 1)` with `llm_with_tools.invoke`). Ziro's retries are the retry-wrapped adapter beneath `invoke` plus that returned-failure loop; the main agent has no provider failover (only subagent candidate lists do), so "after retries and failover" means after both. (a) An exception escaping the block (`except Exception as exc`, not `GraphBubbleUp`): `_fire_stop_failure(runner, _hook_ctx, error=cc_failure_type(exc), details=str(exc)[:2000], last=f"Error: {exc}")`, then re-raise. (b) The `if failed:` fallback path: `_fire_stop_failure(..., error=cc_failure_type(None, finish_reason=finish_reason), details=json.dumps(why), last=fallback)` before returning the fallback. `_fire_stop_failure` runs `runner.run(HookEvent.stop_failure, _hook_ctx(HookEvent.stop_failure, event_data={"error": ..., "error_details": ..., "last_assistant_message": ...}))` inside `try/except Exception` (logged; never masks the original failure). Matcher on `error`. Output ignored (Task 3).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_stop_failure.py
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from ziro.hooks.cc import cc_failure_type
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []


def _rec(ctx):
    seen.append(dict(ctx.event_data))
    return HookDecision()


class _Err(Exception):
    def __init__(self, code):
        super().__init__(f"http {code}")
        self.status_code = code


@pytest.mark.parametrize("code,kind", [(429, "rate_limit"), (529, "overloaded"), (401, "authentication_failed"),
                                       (400, "invalid_request"), (404, "model_not_found"), (503, "server_error"),
                                       (None, "unknown")])
def test_failure_type(code, kind):
    assert cc_failure_type(_Err(code) if code else RuntimeError("x")) == kind
    assert cc_failure_type(None, finish_reason="length") == "max_output_tokens"


def _graph(monkeypatch, invoke):
    import ziro.graph.nodes as N
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    monkeypatch.setattr(N, "_RETURNED_FAILURE_BACKOFF_S", ())
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = invoke
    hooks = HooksConfig(hooks=[HookSpec(name="f", event=HookEvent.stop_failure, python=f"{__name__}:_rec")])
    return build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(AgentSpec(hooks=hooks)))


async def test_raised_failure_fires_and_reraises(monkeypatch):
    seen.clear()

    def boom(*a, **k):
        raise _Err(429)

    g = _graph(monkeypatch, boom)
    with pytest.raises(_Err):
        await g.ainvoke({"messages": [HumanMessage("hi")]}, {"configurable": {"thread_id": "s1", "user_id": "u"}})
    assert seen and seen[0]["error"] == "rate_limit" and seen[0]["last_assistant_message"] == "Error: http 429"


async def test_returned_failure_fires_with_fallback_text(monkeypatch):
    seen.clear()
    g = _graph(monkeypatch, lambda *a, **k: AIMessage("", response_metadata={"finish_reason": "length"}))
    await g.ainvoke({"messages": [HumanMessage("hi")]}, {"configurable": {"thread_id": "s2", "user_id": "u"}})
    assert seen[0]["error"] == "max_output_tokens" and seen[0]["last_assistant_message"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_stop_failure.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'cc_failure_type'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_stop_failure.py tests/test_nodes.py tests/test_hooks.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): StopFailure after the model call fails past retries (D78)` (trailer).

### Task 17: Turn-start events: `UserPromptExpansion`, `InstructionsLoaded`, `Setup` (D78)

**Files:**
- Create: `packages/ziro-core/src/ziro/hooks/setup.py`
- Modify: `packages/ziro-core/src/ziro/agents_md.py` (new `find_agents_md`; `load_agents_md` uses it, output unchanged), `packages/ziro-core/src/ziro/hooks/runner.py` (`HookRunner.fire_async`), `packages/ziro-core/src/ziro/hooks/registry.py` (pending-context store), `packages/ziro-core/src/ziro/context/providers.py` (`HooksContextProvider.snapshot`)
- Test: `tests/test_hooks_turn_start_d78.py` (new)

**Interfaces:**
- Produces:
  - `ziro.agents_md.find_agents_md(cfg: AgentsMdConfig, root: Path | None = None) -> Path | None`: the first `cfg.fallback` file under `root` (default `resolve_workspace_root()`) that is a file with non-empty text; `None` when `cfg.enabled` is false. `load_agents_md` reads through it (same text, same cap).
  - `HookRunner.fire_async(event: HookEvent, ctx: HookContext, on_done: Callable[[HookOutcome], None] | None = None) -> None`: submits `self.run(event, ctx)` to `_CC_POOL` and returns at once; `on_done` gets the outcome; every exception is logged, never raised.
  - `ziro.hooks.registry.add_pending_context(thread_id: str, text: str) -> None` and `pop_pending_context(thread_id: str) -> str` (texts joined by a blank line, then cleared; under the module lock). PostModelSwitch (Task 18) writes here.
  - `ziro.hooks.setup.fire_setup(plugin_id: str, trigger: Literal["init", "maintenance"], *, headless: bool = False) -> int` (the PR 5 call point): specs = `[s for s in discovery.enabled_plugin_hook_specs(headless=headless) if s.plugin_id == plugin_id and s.event is HookEvent.setup]` (so untrusted, strict or headless means none run; after an update changes the content hash the plugin needs re-consent first, D59); runs them through `HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))` with `hook_context(HookEvent.setup, {"configurable": {"thread_id": None, "workspace": str(resolve_workspace_root())}}, event_data={"trigger": trigger})`; returns the number of matching specs; never raises (logs). Output and exit code discarded (Task 3).
  - `ziro.hooks.setup.fire_setup_init(configurable: Mapping[str, object]) -> None`: only when `configurable.get("plugins_headless") is False` (an interactive session, D66): for each id in `discovery.active_ids_from_configurable(configurable)` whose plugin has a `setup` hook component and whose `version` differs from `<USER_ROOT>/plugins/setup_state.json[id]`, `fire_setup(id, "init")` then records `{id: version}` (`atomic_write_json`). Never raises.
  - `HooksContextProvider.snapshot`, in this order (Task 10's steps keep their place): at the `session_start` point (first fire for the thread, or `turn.reset`): (1) `session_start` (Task 10); (2) InstructionsLoaded: unless `configurable.get("omit_agents_md")`, `cfg = turn.profile.load_agents_md_config()`; when `cfg.enabled` and `find_agents_md(cfg, workspace)` returns a path (the file `AgentsMdProvider.snapshot` loads through `load_agents_md`), `self.runner.fire_async(HookEvent.instructions_loaded, hook_context(..., event_data={"file_path": str(path), "memory_type": "Project", "load_reason": "compact" if turn.reset else "session_start"}))` (`memory_type` is always `Project`: Ziro reads AGENTS.md only from the workspace root); (3) on the first fire only, `await asyncio.to_thread(fire_setup_init, configurable)`. Then (4) Task 14's skill-hook registration; (5) UserPromptExpansion: when the last non-synthetic human message carries `additional_kwargs["ziro_plugin_command"]` (set by PR 2's `make_invocable_command` and `finish_pending_macro`, the `#` expansion seam; reading it here covers TUI, REPL and `-p` in the one place that holds the runner), `await self.runner.arun(HookEvent.prompt_expansion, hook_context(..., event_data={"expansion_type": "slash_command", "command_name": tag, "command_args": additional_kwargs.get("ziro_plugin_args", ""), "command_source": "plugin", "prompt": turn.user_message}))`; `deny` raises `TurnBlocked(reason)` (the refusal shows the reason to the user, no model call); its context joins this turn's text; (6) `pre_turn` (Task 10); (7) `pop_pending_context(thread_id)` joins this turn's text (PostModelSwitch, Task 18). A backgrounded `#` fork (no tagged turn) fires no expansion event.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_turn_start_d78.py
import json
import sys
from unittest.mock import MagicMock

from langchain_core.messages import HumanMessage

from ziro.context.types import TurnBlocked, TurnContext
from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

calls: list = []


def _rec(ctx):
    calls.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context=f"{ctx.event.value}-ctx")


def _deny(ctx):
    return HookDecision(verb="deny", reason="not now")


def _runner(fn, *events):
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name=f"h{i}", event=e, python=f"{__name__}:{fn}") for i, e in enumerate(events)])))


def _turn(msgs, tmp_path, reset=False, **cfg):
    prof = MagicMock(agent_id="a")
    from ziro.agents_md import AgentsMdConfig
    prof.load_agents_md_config.return_value = AgentsMdConfig()
    return TurnContext(config={"configurable": {"thread_id": "t1", "workspace": str(tmp_path), **cfg}}, profile=prof,
                       user_message=msgs[-1].content, todos=[], messages=tuple(msgs), reset=reset)


async def test_expansion_fires_for_tagged_turn_and_blocks(tmp_path):
    from ziro.context.providers import HooksContextProvider

    calls.clear()
    tagged = HumanMessage("Review x", additional_kwargs={"ziro_plugin_command": "mp:review", "ziro_plugin_args": "x"})
    snap = await HooksContextProvider(_runner("_rec", HookEvent.prompt_expansion)).snapshot(_turn([tagged], tmp_path))
    assert calls == [("prompt_expansion", {"expansion_type": "slash_command", "command_name": "mp:review",
                                           "command_args": "x", "command_source": "plugin", "prompt": "Review x"})]
    assert "prompt_expansion-ctx" in snap.text
    calls.clear()
    await HooksContextProvider(_runner("_rec", HookEvent.prompt_expansion)).snapshot(_turn([HumanMessage("plain")], tmp_path))
    assert calls == []
    try:
        await HooksContextProvider(_runner("_deny", HookEvent.prompt_expansion)).snapshot(_turn([tagged], tmp_path))
    except TurnBlocked as exc:
        assert exc.reason == "not now"
    else:
        raise AssertionError("expected TurnBlocked")


async def test_instructions_loaded_on_start_and_compact(tmp_path):
    import time
    from ziro.context.providers import HooksContextProvider

    calls.clear()
    (tmp_path / "AGENTS.md").write_text("rules", encoding="utf-8")
    p = HooksContextProvider(_runner("_rec", HookEvent.instructions_loaded))
    await p.snapshot(_turn([HumanMessage("a")], tmp_path))
    await p.snapshot(_turn([HumanMessage("a")], tmp_path, reset=True))
    end = time.monotonic() + 2
    while len(calls) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert sorted(c[1]["load_reason"] for c in calls) == ["compact", "session_start"]
    assert calls[0][1]["file_path"].endswith("AGENTS.md") and calls[0][1]["memory_type"] == "Project"


async def test_post_model_switch_context_delivered_once(tmp_path):
    from ziro.context.providers import HooksContextProvider
    from ziro.hooks.registry import add_pending_context

    add_pending_context("t1", "now on model B")
    p = HooksContextProvider(_runner("_rec"))
    first = await p.snapshot(_turn([HumanMessage("a")], tmp_path))
    second = await p.snapshot(_turn([HumanMessage("a"), HumanMessage("b")], tmp_path))
    assert "now on model B" in first.text and (second is None or "now on model B" not in second.text)


def _setup_plugin(tmp_path, monkeypatch, out):
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    script = tmp_path / "s.py"
    script.write_text(f"import sys, json; open(r'{out}', 'a').write(json.load(sys.stdin)['trigger'] + '\\n')\n",
                      encoding="utf-8")
    d = tmp_path / "plugins" / "sp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "sp", "version": "1.0.0"}), encoding="utf-8")
    (d / "hooks").mkdir()
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"Setup": [{"matcher": "init|maintenance", "hooks": [
        {"type": "command", "command": sys.executable, "args": [str(script)]}]}]}}), encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none", enabled_state={})
    pid = next(p.id for p in discovery.get_registry().plugins())
    trust.record_plugin_trust(pid, d)
    return pid


def test_fire_setup_maintenance_and_init_once_per_version(tmp_path, monkeypatch):
    from ziro.hooks.setup import fire_setup, fire_setup_init

    out = tmp_path / "out.txt"
    pid = _setup_plugin(tmp_path, monkeypatch, out)
    assert fire_setup(pid, "maintenance") == 1
    cfg = {"thread_id": "t", "plugins_headless": False, "plugin_active_ids": [pid]}
    fire_setup_init(cfg)
    fire_setup_init(cfg)
    fire_setup_init({**cfg, "plugins_headless": True})
    assert out.read_text(encoding="utf-8").split() == ["maintenance", "init"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_turn_start_d78.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.hooks.setup'` and `ImportError: cannot import name 'add_pending_context'`.
- [x] **Step 3: Implement** the interfaces above. Reuse the autouse fixture that clears the module stores (Task 6), extended to `_PENDING_CONTEXT`.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_turn_start_d78.py tests/test_hooks_context_provider.py tests/test_skill_hooks.py tests/test_agents_md.py tests/test_agents_md_injection.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): UserPromptExpansion, InstructionsLoaded and Setup (init, maintenance call point) (D78)` (trailer).

### Task 18: Model switch: `PreModelSwitch`, `PostModelSwitch` (D78)

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.switch_model`, `switch_thread`, new `ModelSwitchRefused`, `_model_switch_data`, `_post_model_switch`), `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent` candidate loop), `packages/ziro-core/src/ziro/graph/graph.py` (`build_hook_runner`: a profile without `load_hooks_config` gets an empty native config), `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession._bind_graph` builds `self._hook_runner = build_hook_runner(self.profile, headless=False, top_level=True)` and passes `hook_runner=` to `build_graph`; `rebuild_for_model(model, *, source=None, approve=None)`; `switch_thread`), `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_model`), `packages/ziro-cli/src/ziro_cli/tui/app.py` (the `/model` command and `ModelPickerModal` call sites of `self.runner.switch_model`)
- Test: `tests/test_hooks_model_switch.py` (new)

**Interfaces:**
- Produces:
  - `class ModelSwitchRefused(ValueError)` in `ziro/runtime/runner.py` (a `ValueError`, so `ZiroTUI._switch_worker` already prints it in red).
  - `_model_switch_data(from_model: str, to_model: str, requested: str, source: str, messages: Sequence[BaseMessage]) -> dict[str, object]`: `{"from_model", "to_model", "requested_model", "source", "context_tokens": <total_tokens of the last AIMessage usage_metadata, else 0>, "prompt_cache_warm": False, "cache_ttl": "5m", "estimated_cache_write_usd": 0, "pricing": "default"}`. Matcher target `to_model` (Task 2 strips `[1m]`).
  - `TurnRunner.switch_model(model: str, *, source: Literal["command", "picker"] | None = None, approve: Callable[[InterruptRequest], Awaitable[InterruptResponse]] | None = None) -> None`: `source=None` (internal rebinds: key change, provider default, flavour, SDK `Agent.switch_model`) fires nothing. Otherwise, before the change: `pre = await self._hook_runner.arun(HookEvent.pre_model_switch, hook_context(HookEvent.pre_model_switch, self._config, event_data=data))`; `deny` raises `ModelSwitchRefused(pre.reason or "A PreModelSwitch hook refused the switch")`; `interrupt` with `payload["hitl"]` calls `approve(InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason=f"A plugin hook asks to confirm the switch to {model}: {pre.reason}", payload={"model": model}, options=["allow", "deny"], default_action="deny"))` and raises `ModelSwitchRefused` unless the answer is `allow` (no `approve` means refused). Then today's body. After it: `_post_model_switch(prev, self.active_model, source)` awaits `post_model_switch` and `add_pending_context(self.thread_id, post.context_text)` when non-empty.
  - `TurnRunner.switch_thread`: when the restored pair differs from the previous one, `self._hook_runner.fire_async(HookEvent.post_model_switch, ..., on_done=lambda o: add_pending_context(thread_id, o.context_text) if o.context_text else None)` with `source="resume"` (the method stays sync).
  - TUI: the `ModelPickerModal` callback calls `self.runner.switch_model(model, source="picker", approve=self._approve_cross)`; the `/model <id>` command calls `self.runner.switch_model(arg, source="command", approve=self._approve_cross)`; the settings key-rebind and provider-default call sites stay `source=None`.
  - REPL: `ChatSession.rebuild_for_model(model, *, source=None, approve=None)` and `ChatSession.switch_thread` mirror the runner (same events, same refusal); `builtins._model` queues `rebuild_for_model(arg, source="command", approve=lambda req: asyncio.to_thread(render_interactive, req, console))` wrapped so `ModelSwitchRefused` prints `[yellow]Model switch refused: <reason>[/yellow]`. `ChatSession._bind_graph` now passes its own runner (the F30 comment is replaced: `build_hook_runner` tolerates profiles without `load_hooks_config`).
  - `orchestrator.run_subagent`: in `for i, model in enumerate(candidates)`, when `i > 0` and `spawn_ctx.runner` is set, `await spawn_ctx.runner.arun(HookEvent.post_model_switch, hook_context(..., config, event_data=_model_switch_data(candidates[i - 1], model, model, "auto", [])))` inside the existing `try`; its context goes to `add_pending_context(parent_thread, ...)`. This is the only `auto` source: the top-level agent has no provider failover in Ziro.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_model_switch.py
import types

import pytest

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []


def _rec(ctx):
    seen.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context="switched note") if ctx.event is HookEvent.post_model_switch else HookDecision()


def _deny(ctx):
    return HookDecision(verb="deny", reason="budget")


def _ask(ctx):
    return HookDecision(verb="interrupt", reason="sure?", payload={"hitl": True})


def _stub(fn):
    from ziro.runtime.runner import TurnRunner

    r = object.__new__(TurnRunner)
    r.thread_id, r.active_model, r.active_provider, r._config = "t1", "m/a", "openrouter", {"configurable": {"thread_id": "t1"}}
    r._hook_runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="p", event=HookEvent.pre_model_switch, python=f"{__name__}:{fn}"),
        HookSpec(name="q", event=HookEvent.post_model_switch, python=f"{__name__}:_rec")])))
    applied = []

    def _rebuild():
        applied.append(r.model_override)
        r.active_model = r.model_override

    r._persist_thread_llm, r._rebuild_graph = (lambda: None), _rebuild

    async def _msgs():
        return []

    r.get_state_messages = _msgs
    return r, applied


async def test_user_switch_fires_pre_and_post_and_queues_context():
    from ziro.hooks.registry import pop_pending_context

    seen.clear()
    r, applied = _stub("_rec")
    await r.switch_model("m/b[1m]", source="command")
    assert applied == ["m/b[1m]"]
    assert [e for e, _ in seen] == ["pre_model_switch", "post_model_switch"]
    assert seen[0][1]["from_model"] == "m/a" and seen[0][1]["source"] == "command" and seen[0][1]["cache_ttl"] == "5m"
    assert pop_pending_context("t1") == "switched note"


async def test_deny_refuses_and_internal_switch_fires_nothing():
    from ziro.runtime.runner import ModelSwitchRefused

    seen.clear()
    r, applied = _stub("_deny")
    with pytest.raises(ModelSwitchRefused, match="budget"):
        await r.switch_model("m/b", source="picker")
    assert applied == []
    await r.switch_model("m/c")
    assert applied == ["m/c"] and seen == []


async def test_ask_uses_approve():
    from ziro.graph.interrupts import InterruptResponse
    from ziro.runtime.runner import ModelSwitchRefused

    r, applied = _stub("_ask")

    async def no(req):
        return InterruptResponse(action="deny", source="human")

    async def yes(req):
        return InterruptResponse(action="allow", source="human")

    with pytest.raises(ModelSwitchRefused):
        await r.switch_model("m/b", source="command", approve=no)
    await r.switch_model("m/b", source="command", approve=yes)
    assert applied == ["m/b"]
```

  Plus one test appended to `tests/test_subagents.py` (its helpers): with `spawn_ctx.runner` holding a native `post_model_switch` spec, a first candidate whose fake child graph raises and a second that succeeds produce one `post_model_switch` call with `source == "auto"` and `from_model` = the first candidate (`resolve_subagent_run_config` monkeypatched to two candidates).

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_model_switch.py -q -p no:cacheprovider`. Expected: FAIL, `TypeError: switch_model() got an unexpected keyword argument 'source'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_model_switch.py tests/test_subagents.py tests/test_subagent_failover.py tests/test_runner.py tests/test_tui.py tests/test_session_coupling.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): PreModelSwitch and PostModelSwitch on /model, picker, resume and subagent failover (D78)` (trailer).

### Task 19: `MessageDisplay` (D78)

**Files:**
- Create: `packages/ziro-core/src/ziro/hooks/display.py`
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.display_reply`, `print_once`), `packages/ziro-cli/src/ziro_cli/tui/app.py` (`ZiroTUI._drive`, `_finalize_turn`), `packages/ziro-cli/src/ziro_cli/main.py` (`chat`: the `console.print(Markdown(reply_text))` line; the `-p` print of `out["reply"]`)
- Test: `tests/test_hooks_message_display.py` (new), `tests/test_tui.py` (one test)

**Interfaces:**
- Produces:
  - `display_text(runner: HookRunner | None, config: Mapping[str, object], reply: str, *, message_id: str, turn_id: str) -> str` (sync; callers run it with `asyncio.to_thread`): returns `reply` when `runner` is `None` or `reply` is empty; else `runner.run(HookEvent.message_display, hook_context(HookEvent.message_display, config, event_data={"index": 0, "final": True, "delta": reply, "turn_id": turn_id, "message_id": message_id}))`; returns `outcome.payload["display_content"]` when it is a `str`, else `reply`; any exception or hook failure returns `reply` (timeout 10 s, Task 2). No matcher.
  - `TurnRunner.display_reply(self, res: TurnResult) -> str` (async): `message_id` = the `id` of the last `AIMessage` in `res.raw["messages"]` (or `""`), `turn_id` = `uuid.uuid4().hex`; calls `display_text` with `self._hook_runner` and `self._config`.
  - TUI: `_drive` computes `shown = await self.runner.display_reply(res)` right after `_submit_turn` and calls `self._finalize_turn(res, shown=shown)`; `_finalize_turn(res, *, shown: str | None = None)`: when `shown` is set and differs from `res.reply`, the streamed live answer is dropped (`live.take_answer()` discarded) and `log.add_agent(shown)` is committed instead; otherwise today's body. State, checkpoint, voice read-back and the model keep `res.reply`.
  - REPL `chat`: `display = await asyncio.to_thread(display_text, session._hook_runner, session.config, reply_text, message_id=..., turn_id=uuid.uuid4().hex)` (Task 18 gives `ChatSession` its runner) and prints `Markdown(display)`; titles and voice keep `reply_text`.
  - `-p`: `print_once` adds `out["display_reply"]` (each turn's `display_reply` joined like `reply`); plain `-p` prints `out["display_reply"]`; `--json` keeps `reply` (the original) and carries `display_reply`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_hooks_message_display.py
import time

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.display import display_text
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []


def _replace(ctx):
    seen.append(dict(ctx.event_data))
    return HookDecision(verb="modify", payload={"display_content": "SHOWN"})


def _boom(ctx):
    raise RuntimeError("x")


def _runner(fn):
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="d", event=HookEvent.message_display, python=f"{__name__}:{fn}")])))


def test_display_replaces_printed_text_only():
    seen.clear()
    assert display_text(_runner("_replace"), {"configurable": {"thread_id": "t"}}, "ORIGINAL",
                        message_id="m1", turn_id="u1") == "SHOWN"
    assert seen == [{"index": 0, "final": True, "delta": "ORIGINAL", "turn_id": "u1", "message_id": "m1"}]


def test_failure_or_no_runner_shows_original():
    assert display_text(_runner("_boom"), {"configurable": {}}, "ORIGINAL", message_id="", turn_id="") == "ORIGINAL"
    assert display_text(None, {"configurable": {}}, "ORIGINAL", message_id="", turn_id="") == "ORIGINAL"
    assert display_text(_runner("_replace"), {"configurable": {}}, "", message_id="", turn_id="") == ""
```

  In `tests/test_tui.py`, beside the existing `_finalize_turn` / reply tests, add `test_message_display_replaces_committed_answer_only`: the fake runner's `display_reply` returns `"SHOWN"` for a turn whose `res.reply` is `"ORIGINAL"`; after the turn the transcript contains `SHOWN` and not `ORIGINAL`, and `runner.runs[0]` (what the graph got) is unchanged.

- [x] **Step 2: Run** `uv run pytest tests/test_hooks_message_display.py -q -p no:cacheprovider` and `uv run pytest tests/test_tui.py -q -p no:cacheprovider -k message_display`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.hooks.display'` and the TUI test sees `ORIGINAL`.
- [x] **Step 3: Implement** the interfaces above. The TUI never runs the hook on the UI thread (`display_reply` uses `asyncio.to_thread`).
- [x] **Step 4: Run** `uv run pytest tests/test_hooks_message_display.py tests/test_tui.py tests/test_runner.py tests/test_repl_banner.py -q -p no:cacheprovider`; on Linux also `uv run pytest tests/test_tui_snapshots.py -q -p no:cacheprovider` (must pass unchanged: no hook, no change). Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(hooks): MessageDisplay rewrites only the printed final answer (D78)` (trailer).

### Task 19b: `/clear` and `/compact [instructions]` (D96)

**Files:**
- Modify: `packages/ziro-core/src/ziro/compaction/summarizer.py` (`SummarizeFn` Protocol, `instructions` parameter and prompt line, Decision 33), `packages/ziro-core/src/ziro/compaction/node.py` (`compaction_node` manual branch; new `run_manual_compaction`, `COMPACTION_OFF_NOTICE`), `packages/ziro-core/src/ziro/graph/graph.py` (`build_graph`: `_route_start`, `_route_after_compaction` when the compaction node exists), `packages/ziro-core/src/ziro/runtime/runner.py` (module-level `fire_session_end`; `TurnRunner._fire_session_end(self, reason: str = "other")` delegates to it; new `TurnRunner.clear_conversation`, `TurnRunner.compact_now`), `packages/ziro-core/src/ziro/context/providers.py` (`HooksContextProvider` `clear` source, Decision 17), `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession.clear_conversation`, `ChatSession.compact_now`), `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_clear`, `_compact`, registered in `register_builtins`), `packages/ziro-cli/src/ziro_cli/commands/registry.py` (delete `RETIRED_COMMANDS["clear"]`), `packages/ziro-cli/src/ziro_cli/tui/app.py` (`_handle_command`: `clear` and `compact` branches next to `new`; `action_clear_conversation`; `_start_new_thread(self, *, clear: bool = False)`; `_compact_now`), `tests/test_tui.py` (`_FakeRunner` gains `clear_conversation_calls: int = 0`, `compact_calls: list[str]` (default empty list), `clear_conversation()`, `async compact_now(instructions="")` returning `["Compacted 3 messages."]`; `test_tui_thread_new_and_retired_hints` is rewritten for `/clear` as below), `tests/test_commands.py` (`test_retired_commands_hint_and_consume`: delete only the line `assert "merged into /thread new" in out`)
- Test: `tests/test_clear_compact.py` (new)

**Interfaces:**
- Produces (Decision 33):
  - `ziro.compaction.node.COMPACTION_OFF_NOTICE = "Compaction is off for this agent (compaction_policy.yaml enabled: false)."`; `async def run_manual_compaction(graph: CompiledStateGraph, config: RunnableConfig, *, enabled: bool, instructions: str = "") -> list[str]` (returns the run's `turn_notices`).
  - `ziro.compaction.summarizer.SummarizeFn` (Protocol) and `make_summarizer(...)` returning `summarize(existing_summary, dropped, instructions="")`.
  - `ziro.runtime.runner.fire_session_end(profile: ProfileLike, thread_id: str | None, *, reason: str, runner: HookRunner | None = None) -> None` (the old `_fire_session_end` body; `runner` falls back to the hooks.yaml-only runner; the `HookContext` gains `event_data={"reason": reason}`; never raises). `TurnRunner._fire_session_end(reason="other")` calls it with `getattr(self, "_hook_runner", None)`.
  - `TurnRunner.clear_conversation(self) -> None`: `self._fire_session_end("clear")`, `self.new_thread()`, `self._config["configurable"]["session_start_source"] = "clear"`. `TurnRunner.compact_now(self, instructions: str = "") -> list[str]` (async): `run_manual_compaction(self.graph, self._config, enabled=self.profile.load_compaction_config().enabled, instructions=instructions)`.
  - `ChatSession.clear_conversation(self) -> None`: `fire_session_end(self.profile, self.thread_id, reason="clear", runner=build_hook_runner(self.profile, headless=False, top_level=True))` inside `try/except Exception` (logged), `self.clear_thread()`, `self.config["configurable"]["session_start_source"] = "clear"`. `ChatSession.compact_now(self, instructions: str = "") -> list[str]` (async): same as the runner's on `self.graph`, `self.config`.
  - Builtins: `Command("clear", "Start a fresh conversation (hooks see it as clear).", _clear, usage="/clear", interactive_only=True, category="session")`; `Command("compact", "Compact the conversation now; optional instructions focus the summary.", _compact, usage="/compact [instructions]", category="session")`. `_clear`: `session.pending_coro = _clear_coro(session, console)`, where `async def _clear_coro` runs `await asyncio.to_thread(session.clear_conversation)` (SessionEnd hooks block, so never on the prompt's loop), then `console.print(f"[dim]Started a fresh conversation: {session.thread_id}[/dim]")`. `_compact`: `session.pending_coro = _compact_coro(session, arg, console)`, where `async def _compact_coro(session, instructions, console)` prints each notice of `await session.compact_now(instructions)` as `[dim]<rich-escaped notice>[/dim]`.
  - TUI: `name == "clear"` calls `self.action_clear_conversation()` (a copy of `action_new_thread` whose switch coroutine is `self._start_new_thread(clear=True)` and notice `Started a fresh conversation`); `_start_new_thread(clear=True)` calls `self.runner.clear_conversation()` instead of `self.runner.new_thread()`, the rest unchanged. `name == "compact"` runs `self.run_worker(self._compact_now(arg), exclusive=True)`; `_compact_now(instructions)` writes each notice of `await self._submit(self.runner.compact_now(instructions))` to the transcript as `[dim]...[/dim]` (markup-escaped) and then `await self._refresh_usage()`.
- Consumes: Tasks 8 (`_hook_runner`, `build_hook_runner`), 10 (`HooksContextProvider`), 13 (compaction hooks).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_clear_compact.py
"""D96: /clear and /compact [instructions], hook source clear, trigger manual, SessionEnd reason clear."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage

from tests.test_compaction import _msgs
from ziro.compaction.models import CompactionConfig
from ziro.compaction.node import COMPACTION_OFF_NOTICE, make_compaction_node, run_manual_compaction

SIX = [("h", "a"), ("a", "b"), ("h", "c"), ("a", "d"), ("h", "e"), ("a", "f")]


def _node(summarizer, runner=None):
    cfg = CompactionConfig(keep_recent_min=2, model_context_window=100000)
    return make_compaction_node(summarizer, cfg, model="m", window=100000, schema_bytes_fn=lambda a: 0, runner=runner)


def test_manual_compaction_forces_and_passes_instructions():
    seen: list = []

    def summ(existing, dropped, instructions=""):
        seen.append(instructions)
        return "S"

    node = _node(summ)
    state = {"messages": _msgs(SIX), "turn_notices": []}
    assert node(state, {"configurable": {"thread_id": "t"}}) == {}  # automatic path: under the trigger
    out = node(state, {"configurable": {"thread_id": "t", "compact_manual": {"instructions": "keep the API names"}}})
    assert len(out["messages"]) == 4 and out["running_summary"] == "S" and seen == ["keep the API names"]
    assert out["turn_notices"] == ["Compacted 4 messages."]
    assert node({"messages": [], "turn_notices": []},
                {"configurable": {"compact_manual": {"instructions": ""}}}) == {"turn_notices": ["Nothing to compact."]}


def test_manual_compaction_hooks_see_trigger_manual():
    from tests.test_hooks_lifecycle_sites import _ev, _runner
    from ziro.hooks.models import HookEvent

    _ev.clear()
    node = _node(lambda existing, dropped: "S", runner=_runner((HookEvent.pre_compact, "_rec"),
                                                              (HookEvent.post_compact, "_rec")))
    node({"messages": _msgs(SIX), "turn_notices": []}, {"configurable": {"thread_id": "t", "compact_manual": {}}})
    assert [(e, d["trigger"]) for e, d in _ev] == [("pre_compact", "manual"), ("post_compact", "manual")]


def test_summarizer_prompt_carries_instructions():
    from ziro.compaction.summarizer import make_summarizer

    llm = MagicMock()
    llm.invoke.return_value = AIMessage(content="new")
    summarize = make_summarizer(llm, CompactionConfig())
    assert summarize("", [HumanMessage("x")], "keep numbers") == "new"
    assert "The user asked the summary to focus on: keep numbers" in llm.invoke.call_args[0][0]
    summarize("", [HumanMessage("x")])
    assert "focus on" not in llm.invoke.call_args[0][0]


async def test_compact_routes_start_to_compaction_to_end_without_model_call(monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage("ok")
    spec = AgentSpec(compaction=CompactionConfig(strategy="trim", keep_recent_min=2, model_context_window=100000))
    g = build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(spec))
    cfg = {"configurable": {"thread_id": "tc", "user_id": "u"}}
    for text in ("one", "two", "three"):
        await g.ainvoke({"messages": [HumanMessage(text)]}, cfg)
    assert await run_manual_compaction(g, cfg, enabled=True) == ["Compacted 4 messages."]
    assert llm.invoke.call_count == 3
    assert len((await g.aget_state(cfg)).values["messages"]) == 2
    out = await g.ainvoke({"messages": [HumanMessage("four")]}, cfg)  # nothing persisted reroutes a turn
    assert out["messages"][-1].content == "ok" and llm.invoke.call_count == 4
    assert await run_manual_compaction(g, cfg, enabled=False) == [COMPACTION_OFF_NOTICE]


async def test_clear_source_on_the_new_thread():
    from tests.test_hooks_context_provider import _runner, calls
    from ziro.context.providers import HooksContextProvider
    from ziro.context.types import TurnContext

    calls.clear()
    turn = TurnContext(config={"configurable": {"thread_id": "new", "session_start_source": "clear"}},
                       profile=MagicMock(agent_id="a"), user_message="hi", todos=[],
                       messages=(HumanMessage("hi"),))
    await HooksContextProvider(_runner()).snapshot(turn)
    assert calls[0] == ("session_start", {"source": "clear"})


def test_clear_conversation_fires_session_end_then_new_thread():
    import ziro.runtime.runner as rr
    from ziro.hooks.models import HookEvent

    seen: list = []
    r = rr.TurnRunner.__new__(rr.TurnRunner)
    r.profile, r.thread_id = object(), "old"
    r._hook_runner = SimpleNamespace(run=lambda ev, ctx: seen.append((ev, ctx.config.get("thread_id"), dict(ctx.event_data))))

    def new_thread():
        r.thread_id = "new"
        r._config = {"configurable": {"thread_id": "new"}}

    r.new_thread = new_thread
    r.clear_conversation()
    assert seen == [(HookEvent.session_end, "old", {"reason": "clear"})]
    assert r.thread_id == "new" and r._config["configurable"]["session_start_source"] == "clear"
    seen.clear()
    r._fire_session_end()
    assert seen[0][2] == {"reason": "other"}


def test_repl_clear_and_compact_commands():
    from rich.console import Console

    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import RETIRED_COMMANDS, CommandRegistry

    reg = CommandRegistry()
    register_builtins(reg)
    assert "clear" not in RETIRED_COMMANDS
    calls: list = []

    async def compact_now(instructions=""):
        calls.append(instructions)
        return ["Compacted 4 messages."]

    s = SimpleNamespace(thread_id="t2", pending_coro=None, clear_conversation=lambda: calls.append("clear"),
                        compact_now=compact_now)
    console = Console(record=True, width=100)
    assert reg.dispatch("/clear", s, console).handled and calls == ["clear"]  # type: ignore[arg-type]
    assert reg.dispatch("/compact keep API names", s, console).handled  # type: ignore[arg-type]
    asyncio.run(s.pending_coro)
    assert calls[-1] == "keep API names" and "Compacted 4 messages." in console.export_text()
```

In `tests/test_tui.py::test_tui_thread_new_and_retired_hints`, replace the `/clear` block (the three lines after `handled = await app._handle_command("/clear")`) with:

```python
        handled = await app._handle_command("/clear")
        await app.workers.wait_for_complete()
        assert handled is True
        assert runner.clear_conversation_calls == 1 and runner.new_thread_calls == 1
        assert "fresh conversation" in _transcript_text(app).lower()
```

and add beside it:

```python
async def test_tui_compact_writes_notices():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/compact keep the API names") is True
        await app.workers.wait_for_complete()
        assert runner.compact_calls == ["keep the API names"]
        assert "Compacted 3 messages." in _transcript_text(app)
```

Also update that test's docstring to: `/thread new starts a fresh thread; /clear starts a fresh conversation (D96); /theme is consumed with a one-line redirect hint instead of falling through to "Unknown command".` (`_FakeRunner` is a dataclass: `compact_calls: list = field(default_factory=list)`.)

- [x] **Step 2: Run** `uv run pytest tests/test_clear_compact.py -q -p no:cacheprovider` and `uv run pytest tests/test_tui.py -q -p no:cacheprovider -k "thread_new_and_retired or compact"`. Expected: FAIL, `ImportError: cannot import name 'COMPACTION_OFF_NOTICE' from 'ziro.compaction.node'`, and the TUI tests fail (`/clear` prints the retired hint, `/compact` is unknown).
- [x] **Step 3: Implement** the interfaces above and Decision 33.
- [x] **Step 4: Run** `uv run pytest tests/test_clear_compact.py tests/test_compaction.py tests/test_hooks_lifecycle_sites.py tests/test_hooks_precompact.py tests/test_hooks_session_end.py tests/test_hooks_context_provider.py tests/test_code_hooks.py tests/test_commands.py tests/test_runner.py tests/test_memory_extract_registry.py -q -p no:cacheprovider` and `uv run pytest tests/test_tui.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(commands): /clear and /compact [instructions] with SessionStart clear, SessionEnd clear and manual compaction triggers (D96)` (trailer).

### Task 20: Gates, AGENTS.md, acceptance, run log, push and PR

**Files:**
- Modify: `AGENTS.md` (sections "Hooks (F01, ...)" and "Plugins - Track J"), `docs/superpowers/plans/2026-10-18-plugins-cc-log.md` (append), this plan (ticks)
- Scratch (never committed): `.nightly/pr3-scan-after.json`, `.nightly/pr3-hooks-after.txt`, `.nightly/pr3-body.md`

- [x] **Step 1: Full suite.** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr3-full.log`; `grep -E "^(FAILED|ERROR) " .nightly/pr3-full.log | sed 's/ - .*//' | sort > .nightly/pr3-failures.txt`; `comm -13 .nightly/baseline-failures.txt .nightly/pr3-failures.txt` prints nothing.
- [x] **Step 2: Types and schema.** `uv run mypy .`: `Success: no issues found`; `git diff feat/plugins-cc-2-agents-commands -- packages | grep -n "^+.*\bAny\b"` prints nothing. `uv run ziro schema --write && git status --short apps/web/public/schemas` (no changes beyond the Task 1 and Task 8a commits) and `uv run ziro schema --check` (exit 0).
- [x] **Step 3: AGENTS.md.** Replace the "Hooks (F01, ...)" paragraph's event list and add, in the same terse style: the new events `subagent_start`, `post_compact`, `permission_request` and the 11 D78 events with their seams (call-site table above); the D79 handler-type matrix (`hooks/cc.py::CC_HANDLER_TYPES`); `ziro.hooks.setup.fire_setup(plugin_id, trigger)` as the Setup call point; `session_start`/`pre_turn` fire from the `hooks` context provider (`HooksContextProvider`, key `hooks`, order 15), a `pre_turn` deny ends the turn via `TurnBlocked`; the chain order (code hooks, deciding subscribers, native YAML, then plugin Claude Code hooks concurrently, merged D50); `parallel: true` on a YAML `HookSpec` or a code `Hook` runs those hooks of one event as one concurrent group at the first one's position (`hooks/runner.py::parallel_plan`, `merge_parallel`: any deny wins, last `modify` in declaration order wins, contexts concatenate; D100), unmarked hooks keep sequential `modify` folding and first-deny stop; `HONORED_VERBS` in `hooks/models.py` is the single source of which verbs each event honors; build hook contexts with `hooks/models.py::hook_context`, never by hand; `hooks/cc.py` owns every Claude Code rule; one runner per top-level session (`graph.py::build_hook_runner`); a Stop deny loops back to `agent` with a `ziro_stop_continue` synthetic message; `HookRunner.arun` at async sites; `mcp_tool` hooks need an async call site; `/clear` (`TurnRunner.clear_conversation` / `ChatSession.clear_conversation`) fires `SessionEnd` reason `clear` through `runtime/runner.py::fire_session_end` and the new thread's first `SessionStart` has source `clear` (`configurable["session_start_source"]`), while `/new` and `/thread new` stay `startup`; `/compact [instructions]` runs the graph's own compaction node now via `compaction/node.py::run_manual_compaction` (`configurable["compact_manual"]` routes `START -> compaction -> END`, no model call, no state key), trigger `manual`, instructions reach the summarizer prompt; stdin never carries `transcript_path` (D89: Ziro writes no CC transcript; hookify, plugin-dev, ralph-loop, remember, skill-creator, customaize-agent, reflexion and langfuse-observability mention it). Plugins section: hooks surface with full CC handler fields (`hooks/cc.py::CcHandler` on `HookSpec.cc`, schema-hidden), import notes for unsupported events and types, skill hooks register per thread on first run, `agent.events` (`ziro.hooks.events.EventChannel`) for SDK hosts. Also, from the cleanup pass: `MessageDisplay` (`hooks/display.py::display_text`) rewrites only what a front-end prints, once per final answer, so a `-p` call with background follow-up turns prints each turn's replacement joined by a blank line, and an empty or blank replacement means no change; hook text on a tool result goes through `graph/nodes.py::_hook_data` (labelled as data, escaped, capped by what `max_tool_message_tokens` leaves after the result), a Command-returning tool gets no pre/post hook context (notices still go out), and a resume replays `permission_request`/`pre_tool` hooks; the `PermissionDenied` retry hint is offered once per call; `StopFailure` fires only after the last failover candidate (`configurable["model_candidate_final"]`) and defaults to a 10 s timeout. No em-dashes.
- [x] **Step 4: Acceptance on the real install (read-only, outside pytest).** `python scripts/plugins_cc_scan.py --json > .nightly/pr3-scan-after.json` and `diff .nightly/pr3-scan-before.json .nightly/pr3-scan-after.json` (expected: identical; the scan reads plugin files, not Ziro behavior). Then run this inventory (it records no trust and writes nothing):

```bash
uv run python - <<'EOF' | tee .nightly/pr3-hooks-after.txt
import collections
from ziro.plugins import discovery
reg = discovery.reload_registry()
try:
    from ziro.hooks.cc import CC_EVENT_MAP, cc_handler
    print("cc module: present")
except ImportError:
    CC_EVENT_MAP, cc_handler = {k: None for k in getattr(discovery, "_CC_TO_ZIRO_EVENT", {})}, None
    print("cc module: absent")
mapped, skipped, built, types, notes = collections.Counter(), collections.Counter(), 0, collections.Counter(), collections.Counter()
for p in reg.plugins():
    for c in p.components:
        if c.kind != "hook":
            continue
        ev = str(c.payload.get("cc_event", ""))
        raw = c.payload.get("handler") or {"type": c.payload.get("type", "command"), "command": c.payload.get("command", "")}
        types[str(raw.get("type", "command"))] += 1
        (mapped if ev in CC_EVENT_MAP else skipped)[ev] += 1
        if cc_handler and cc_handler(ev, raw, plugin_root="") is not None:
            built += 1
    for n in getattr(p, "import_errors", []):
        if n.startswith(("hook ", "asyncRewake")):
            notes[n] += 1
print("plugins", len(reg.plugins()))
print("hook components mapped", dict(sorted(mapped.items())))
print("hook components skipped", dict(sorted(skipped.items())))
print("handler types", dict(types)); print("handlers runnable", built)
print("hook notes", dict(notes))
EOF
```

  Verify and record in the PR body: only D80 events (and any other event outside the 24) appear under skipped, each with its `hook event <Event> is not supported in Ziro` note; `Setup`, `PostToolUseFailure`, `SubagentStart` and the other D78 events present on the install are now mapped (they were skipped before); manifest-declared hooks (caveman, ponytail) are counted; every mapped `command` handler is runnable. Also run `uv run ziro plugin info <id>` for one plugin with hooks (for example the claude-mem install id shown by `uv run ziro plugin list`) and record that its hook notes show there.
- [x] **Step 5 (optional live check, mark as optional in the PR body):** in a scratch dir with a throwaway `ZIRO_HOME`, install the local copy of one simple hook plugin, trust it there, and run `uv run ziro -p "say hi" --json`; record whether its `SessionStart` context reached the turn (inspect the thread checkpoint, not stdout). A failure is recorded, never blocking.
- [x] **Step 6: Review gate** per the runbook: one code-review subagent and one security-review subagent over `git diff feat/plugins-cc-2-agents-commands...HEAD` (focus: Review Focus above, trust gates, subprocess argv handling, env leakage, the permission ceiling, no stdout from hook threads). Fix every finding rated important or higher with a test; list the rest under "Known follow-ups"; re-run Steps 1 and 2.
- [x] **Step 7: Log and commit.** Append the PR 3 section to the run log (tasks, commits, the "Decisions made" list, deviations, gate results, review findings, scan and inventory before/after) and commit `docs(plugins-cc): PR 3 hooks AGENTS.md update and run log` with this plan's ticks (trailer).
- [ ] **Step 8: Push and open the PR.** Write `.nightly/pr3-body.md` (summary; D9, D10, D20, D27 to D30, D35, D42 to D51, D75 as amended by D96 (`/clear` with SessionStart source `clear` and SessionEnd reason `clear`, `/compact [instructions]` with trigger `manual`, `RETIRED_COMMANDS["clear"]` removed), D76 (`BuiltHook`), D78 to D80 (24 events, handler matrix), D89 (transcript gap documented, `transcript_path` omitted), D100 (`parallel` on `HookSpec` and `Hook`, Task 8a), D104 (SessionEnd reason `clear` for `/clear`, `other` for teardown) implemented; H1 to H7 and V4; the scan diff and the inventory before/after; test counts and gate results; review fixes and known follow-ups; manual follow-ups: PR 5 calls `ziro.hooks.setup.fire_setup(plugin_id, "maintenance")` after `ziro plugin update <id>`; the optional live check if not run, mcp_tool hooks on sync-only sites, child graphs not running plugin hooks, D89 transcript gap (no `transcript_path`; the eight plugins named in Decision 21 lose the features that read it; design is a future brainstorm), SessionEnd reasons `logout` and `prompt_input_exit` are never produced (teardown reports `other`); ending with the line `🤖 Generated with [Claude Code](https://claude.com/claude-code)`). Then:

```bash
git push -u origin feat/plugins-cc-3-hooks
gh pr create --base feat/plugins-cc-2-agents-commands --head feat/plugins-cc-3-hooks \
  --title "feat(plugins): Claude Code hook parity, code hooks and events channel (PR 3)" \
  --body-file .nightly/pr3-body.md
```

  Record the PR URL in the run log (commit and push that log line as `docs(plugins-cc): PR 3 URL` with the trailer).
