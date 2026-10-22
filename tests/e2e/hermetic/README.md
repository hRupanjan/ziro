# Hermetic PTY end-to-end tests

Drive the REAL `ziro` (TUI, rich REPL, `-p` / `--json`) through the plugin flows the way users
run it, with no model key, no Langfuse and no network. The existing `tests/e2e` suite needs a
paid key; this layer replaces the model with a local scripted server.

Run: `uv run pytest tests/e2e/hermetic -q` (add `-n 4` to parallelise; every test owns its ports,
tmp dirs and tui-test session), or `-m e2e_hermetic`. About 8 s per launched ziro (the engine import
is the floor), roughly a minute serial, so these carry the `e2e` marker too and stay out of
`-m "not e2e"`. The fast, PTY-free unit tests of the layer run in the normal suite:
`tests/test_e2e_scripted_model.py` (the server) and `tests/test_e2e_hermetic_fixtures.py`
(every fixture plugin passes `plugin validate --strict`). Binary under test: this checkout via `uv run` by default;
`ZIRO_E2E_BIN=installed` or `ZIRO_E2E_BIN=/path/to/ziro` as in `tests/e2e/harness.py::ziro_cmd`.
Tests skip (never fail) when `tui-test`, `node` or `uv` is missing.

## What is faked, and how the child is pointed at it

| Concern | Real Ziro behaviour | How the hermetic run handles it |
| --- | --- | --- |
| Model | the bundled `default` agent pins `provider: openrouter`, whose base URL is a constant (`OPENROUTER_BASE_URL`, no env override) | a user-layer agent override `<ZIRO_HOME>/agents/default/settings.yaml` sets `meta.provider: openai`, `meta.model: scripted-1`; the built-in `openai` provider reads `OPENAI_BASE_URL`, so `OPENAI_BASE_URL=http://127.0.0.1:<port>/v1` plus a dummy `OPENAI_API_KEY` reaches `scripted_model.py` |
| `-p` key guard | `main.py` refuses `-p` unless `OPENROUTER_API_KEY` is set, whatever the provider | a dummy `OPENROUTER_API_KEY` (the literal word `unused`) satisfies the guard; nothing ever talks to OpenRouter |
| Model catalogs | OpenRouter and OpenAI catalogs are fetched live (24 h disk cache in `<ZIRO_HOME>`) | the cache files are pre-seeded fresh, so no fetch is attempted |
| Bundled MCP | `deepwiki` (remote) is enabled in the default agent | disabled by the same user-layer override |
| Update check, keyring | PyPI check on TUI attach; OS keyring | `ZIRO_NO_UPDATE_CHECK=1`; `PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring` |
| `~/.claude`, `~/.ziro` | Claude Code plugins installed on the dev box are discovered (and their MCP servers dialled) | `HOME`, `USERPROFILE`, `CLAUDE_CONFIG_DIR` and `ZIRO_HOME` are throwaway dirs |
| tiktoken | downloads its BPE file into `<TMPDIR>/data-gym-cache` on first use | `TIKTOKEN_CACHE_DIR` is a private dir seeded from the machine's cache (a public vocabulary file); on a cold machine the download is refused by the trap and the heuristic counter takes over |
| Anything else that would leave the machine | | `HTTP(S)_PROXY` points at the scripted server with `NO_PROXY=127.0.0.1,localhost`: a request that would leave arrives as `CONNECT` / absolute-URI and is refused and recorded in `ScriptedModel.stray`; the harness fails the test on it |
| Environment | the developer's shell | the child env is BUILT from a small allowlist (PATH, locale, uv cache, tmp), never copied: no key or `.env` value can reach it |

Known refused probes (`harness.KNOWN_REFUSED_HOSTS`, not failures): `openaipublic.blob.core.windows.net`
(tiktoken, cold cache only) and `openrouter.ai:443`. The latter is a PRODUCT BUG: `get_summary_llm`
passes the unresolved `provider` (None) to `build_adapter`, so the background thread-title call of the
REPL and the TUI goes to OpenRouter even when the agent runs on another provider. Remove the entry
when that is fixed; the hermetic run will then fail on any regression.

## Building blocks (`harness.py`, `conftest.py`, `plugin_fixtures.py`)

* `sandbox` fixture: a `Sandbox` with a throwaway HOME / ZIRO_HOME / workspace / fake `bin/`, the
  `model` fixture's server, and a unique token in the child env. Teardown reaps every process that
  carries the token or lives in the tmp tree, FAILS the test if one outlived the session (it is killed
  anyway), and fails on an unscripted model request or a stray network attempt.
* `sandbox.run(*args)` pipes (stdout and stderr apart): `-p`, `--json`, `ziro plugin ...`.
  `sandbox.repl()` a PTY (`PtyProc.expect / sendline / eof / signal / wait`).
  `sandbox.tui()` the Textual TUI under tui-test on a session of its own (`Tui.wait_text / submit /
  press / quit`). Every wait polls a deadline and returns the moment its condition holds; a failure
  prints the screen (or PTY output) and the scripted model's request log.
* `plugin_fixtures`: `skills_plugin` (with package.json + package-lock.json), `hooks_plugin`,
  `mcp_stdio_plugin` (tiny Python MCP server), `monitor_plugin`, `lsp_plugin` (the repo's fake LSP
  server), `bundle_plugin` (`.mcpb`), `style_plugin` (output style + theme), `marketplace(...)`, and
  `fake_package_managers` / `pm_calls` for the Node gate. `KINDS` maps a short name to each builder.
* `sandbox.extra_env` adds child env (set it before the first launch); `sandbox.claude_home` is the
  fake `~/.claude`.

## Scripting a scenario

```python
from tests.e2e.hermetic.scripted_model import ScriptedModel, Match, say, call

script = [
    call("fs_read", {"path": "notes.txt"}, when=Match(last_user="read my notes")),
    say("The notes say BLUE-HERON.", when=Match(tool_result="BLUE-HERON")),
]
```

* A script is an ordered list of `Step`s. A request is answered by the first pending step whose
  `Match` accepts it (`last_user`, `system`, `tool_result`, `turn`, `tool`, `where=`); a step with no
  `when` accepts anything. `times=None` makes a step reusable (a thread title, say).
* A tool-call step is refused with HTTP 400 when the request did not offer that tool, so a
  misspelled scripted tool fails loudly.
* An unscripted request gets an immediate HTTP 400 (non-retryable, so the child fails fast, never
  hangs) and is recorded in `ScriptedModel.unscripted`; the fixtures assert it is empty at teardown.
* `ScriptedModel.requests` / `.chat_requests` hold every request body: assert the tool list
  (`req.tool_names`), the system prompt (`req.system_text`), the framed plugin text
  (`req.all_text`), and so on. `dump()` prints the whole log on failure.
* `Step(gate=event)` holds a reply until the test opens the gate (interrupts, slow model) with no sleep.
