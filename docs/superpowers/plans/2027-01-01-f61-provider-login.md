# Provider Login Implementation Plan (F61)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A user connects OpenRouter, Anthropic, OpenAI, DeepSeek, OpenCode Zen, OpenCode Go or Ollama from one list, in the TUI, the REPL and the terminal, and the stored login is the one ziro uses. Covers #331, PRs 1 to 7 of the spec.

**Architecture:** A typed catalog in core names each provider. Connecting one writes a small linked entry to `custom_providers.json`, and core answers "is it ready" from that file plus the key. The sign-in steps are one module in the CLI without a screen, and the three front-ends call it.

**Tech Stack:** Python 3.11+, httpx 0.28.1, langchain-anthropic 1.4.8, langchain-openai 1.3.5, Textual, pytest, mypy.

**Spec:** `docs/superpowers/specs/2027-01-01-provider-login-design.md`. Section numbers below point into it. PRs 8 and 9 (browser sign-in) are not in this plan.

## Spec corrections

Each one has a proposal, and the plan is written as if it is accepted. Numbers 1 to 5 change what gets built.

1. **OpenCode wants a Bearer token.** Its [Claude Code page](https://opencode.ai/docs/console/harnesses/claude-code) (read 2027-01-01) says to use `ANTHROPIC_AUTH_TOKEN`, "not `ANTHROPIC_API_KEY`", so the key goes in `Authorization: Bearer`. Ziro's Anthropic adapter sends only `x-api-key`. The spec is silent. *Proposal:* a catalog field `bearer: bool = False`, true for Zen and Go. Their connection adds the header (PR 4).
2. **"Chats already store both values" (section 6) is wrong.** Only an explicit choice is stored (`runner.py:682-691`). A chat that follows the default stores nothing. *Proposal:* sign-out stores the pair for the open chat only. Other chats that followed the default keep following it.
3. **Connected, but no model picked.** A login is saved before the model list (P7, and Esc in 7.4). For Zen, Go and Ollama there is then no model at all. The spec is silent, and today's code would send OpenRouter's default model name. *Proposal:* such a provider is ready, but it is not used as a default and gets no subagent routes. Using it says "Pick a model for OpenCode Zen with `/model`."
4. **Cached subagents keep the old key and address.** Section 7.9 replaces the live registry entry only. Compiled child graphs hold a built adapter (`orchestrator.py:163`, key at `:338-341`). *Proposal:* a credentials counter in the cache key (PR 1).
5. **`ZIRO_LLM_PROVIDER` names a provider that is not connected.** Today an unknown name means OpenRouter in silence (`env_store.py:116`). *Proposal:* a catalog id is returned as it is, so the user reads that it is not connected. A name that is neither registered nor in the catalog still means OpenRouter (PR 5).
6. **`persist_env` changes `os.environ` also when a path is given** (`env_store.py:164-169`). Comments in `cli/secrets.py:37,69` say it does not. So `/secrets delete` also drops an exported key. PR 3 fixes those callers too.
7. **`/model` in a resumed TUI chat keeps the stored provider**, while the REPL guesses again (`runner.py:1078`, `session.py:563`). "Today's behaviour" is therefore two behaviours. *Proposal:* both follow rule 1 of section 6. Between the native three, both guess, as the REPL does.
8. **DeepSeek has only the levels `low`, `high` and `max`**, and treats `adaptive` thinking as `enabled` ([docs](https://api-docs.deepseek.com/guides/anthropic_api), read 2027-01-01). Good news for P5: our request shape is documented. But `medium` is lowered to `low`.
9. **Summaries, titles, memory reflection and prompt hooks would think on DeepSeek**, because they ask for no level, and DeepSeek then thinks by default. That uses up their small output caps. *Proposal:* they pass `"off"`. The native three ignore it, so nothing changes there (PR 4).
10. **Small Ollama windows.** An unknown output limit reserves 4096 tokens (`window.py:64`), which is the whole window of a default install. *Proposal:* the Ollama source reports a quarter of the window as the output limit (PR 4).
11. **A passphrase home can hang the TUI.** `_passphrase_key` (`secrets_store.py:100`) calls `getpass`. *Proposal:* sign-in in the TUI stops with "Run `ziro login <provider>` in a terminal" when the home is locked by a passphrase that was not entered yet.
12. **The F62 spec says F61 PR 2 edits the adapters.** It does not. Only PR 4 does. PR 2 edits the same functions in `core/config.py` and `graph/graph.py`.

Unsure, for the orchestrator to decide:

- **A store that cannot be read, plus an exported key.** The plan keeps today's rule: log a warning and use the exported key. That keeps cron jobs and SSH sessions with a locked keyring working. But it can switch the account, which D6 tries to stop.
- **`ANTHROPIC_CUSTOM_HEADERS` and `OPENAI_ORG_ID`.** The vendor SDKs add these from the environment to every request, whatever the host (`anthropic/_client.py:234`, `openai/_client.py:236`). This is already true for custom providers today. An exported gateway token would reach DeepSeek or OpenCode. I suggest a separate issue, because the fix needs private SDK fields.

## Global Constraints

- `core:` is `packages/ziro-core/src/ziro/`, `cli:` is `packages/ziro-cli/src/ziro_cli/`. Core never imports `ziro_cli`. Line numbers are from `241e54f8`.
- `llm/catalog.py`, `llm/custom.py`, `state/env_store.py` and everything in `cli:onboarding/` import no `ziro.core.config` at module level, and no SDK.
- One branch and one draft PR per section, each on top of the one before. In the final stack, F62's four PRs are below all of these. Say "Part of #331"; only PR 7 says "Closes #331".
- No test uses the network or a real key. HTTP goes through `httpx.MockTransport`.
- No key in a log line, an error, an argument or a screen, not even a part of it. Errors name a status number, never a body.
- No em-dashes in user-facing text. Texts in quotes in the spec and here are exact.
- No declared `Any` where a type is known. `uv run mypy .` is green before each PR.
- Never write stdout or stderr from the graph background thread. Log through `loguru`.
- Tests: `uv run pytest <files> -q`, and at most `-n 4`. CI runs the full suite. The machine is short on memory.

**Where tests run.** CI is Linux only, so Windows is checked by hand.

| | Files |
|---|---|
| On Windows, before each PR | The test files named in the PR, and `tests/test_windows_compat.py`. Most important: atomic replace and locks (PRs 1 and 3), the hidden prompt in the REPL and a key from standard input (PR 5) |
| Linux only | `tests/test_*_snapshots.py` (PR 6). Make them in WSL with `PYTHONPYCACHEPREFIX` set to a Linux folder: `uv run pytest tests/test_*_snapshots.py --snapshot-update`. They skip on Windows |
| CI, not needed by hand | `tests/e2e/hermetic` (runs after a merge), `tests/sandbox` |

## Build order and F62

| PR | Shares with F62 | Can start before F62 is finished |
|---|---|---|
| 1 | `core/config.py` (other functions), `llm/registry.py` (not `build_adapter`), `orchestrator.py` (the same cache key) | Yes. One small conflict in the cache key |
| 3 | `main.py` and `chat_once.py` (other lines) | Yes |
| 2 | `core/config.py` (`get_summary_llm`, `get_reflection_llm`, `get_agent_llm`), `graph.py`, `runner.py`, `agent.py`: the same functions | After F62 PR 2 |
| 4 | Both adapters, `build_adapter`, `core/config.py`, `hooks/cc.py` | After F62 PRs 1 and 2 |
| 5 | `main.py` (the command router), `chat_once.py`, `commands/builtins.py`, `runner.py` | After F62 PR 4. F62 PR 3 is enough if conflicts are fine |
| 6 | `tui/app.py` (`/usage` beside `/login`), the command list and its snapshots | After F62 PR 4 |
| 7 | none (docs) | Last |

No F61 PR changes `guardrails/`. Order: **1 and 3 now** (3 on top of 1), **then 2, 4, 5, 6, 7** on top of F62. F62 adds a test that a core call with `secret_store=` also has `on_usage=`. New code here passes the store by position, or both.

## By-hand checks that need something from the owner

**The orchestrator must ask for these before PR 4 merges.** Keys come through the secret card. The chats cost a little, so ask first.

| PR | Needed | Check |
|---|---|---|
| **4** | **A DeepSeek key with balance** | Check A below |
| **4** | **An OpenCode Console key** whose workspace has **Zen credit and a Go subscription** | Check A below, once for Zen and once for Go |
| 4 | Ollama installed on a machine, one model with tools. No key | Check B below |
| 5 | The same keys again. Free requests only | `ziro login <provider>` with the real key, then a changed key: accepted, then refused |
| 6 | The same keys, optional. Free | The same in the TUI |

PRs 1, 2, 3 and 7 need no key. PR 3 uses made-up values.

**Check A** (scratch `ZIRO_HOME`, entry from section 4.4 written by hand, key through `ziro secrets set <NAME>`):

1. `ziro -p "Read README.md and tell me its first heading"` with `/think high`: a tool call, a second request with the result, and an answer. No 400.
2. In a chat: the same with streaming, then a second message. The earlier thinking is sent back.
3. `/think off`, one message: no thinking in the reply.
4. A long enough chat to run one summary (`/compact`): text comes back, not an empty reply.
5. For OpenCode: no 401 (correction 1), and the log of a local recording proxy, or the Console, shows `ziro/<version>` and no raw chat id.
6. One subagent call on the same provider.

If step 1 fails for one provider, stop and report. The spec's way out is the OpenAI style, which is more work (section 14).

**Check B:** connect with the address, chat with a tool, and compare `context_length` with `ollama ps`. Confirm that `POST /api/generate` with only a model loads it. The [docs](https://github.com/ollama/ollama/blob/main/docs/api.md) say so.

## Review Focus

1. **A pasted key with spaces, a line break, quotes or a non-ASCII character.** A reasonable user expects it to be trimmed, or refused with a clear text, not a crash from the HTTP library. Pinned in Task 11 (`test_odd_pasted_keys`).
2. **The write stops halfway:** the key is saved, then the file refuses. Nothing may look connected, and trying again must work. Pinned in Task 12 (`test_entry_refused_after_key_saved_can_be_retried`).
3. **A ziro started by ziro** (a background job, a nested `ziro -p`) inherits keys that came from the home's `.env`. They must not be called exported. Pinned in Task 6 (`test_inherited_home_value_is_not_exported`).
4. **Two ziro processes write `custom_providers.json` at the same time.** Both entries survive. Pinned in Task 2 (`test_two_writers_keep_both_entries`).
5. **Sign-out while something still holds the old adapter:** a queued message, a monitor wake, a chat title. No request leaves. Pinned in Task 13 (`test_nothing_is_sent_after_sign_out`).

## Where "has a key" means "is ready" today

Every one of these changes, or is listed as staying.

| Place | After |
|---|---|
| `core/config.py:66` `provider_api_key`, `:76-90` `missing_provider_key` | The first stays (it reads a key). The second asks `provider_ready` (PR 1) and is replaced in PR 5 |
| `state/env_store.py:108-117` `default_provider` | Natives by key, then the first ready entry with a model (PR 1) |
| `state/env_store.py:237` `resolve_api_key`, `:250` `api_key_present` | The first stays. The second asks `provider_ready` (PR 1) |
| `subagents/routes.py:58,63` `credentialed_instances`, used at `:89,:148` | `provider_ready`, and a model is known (PR 1) |
| `llm/custom.py:166-169` `CustomCapabilities._resolve` | A keyless entry also lists (PR 1) |
| `cli:main.py:1632-1637`, `cli:cli/chat_once.py:236-240` | Through `missing_provider_key`; new text in PR 5 |
| `cli:onboarding/flow.py:70,158,175`, `cli:tui/app.py:577-579` | Through `api_key_present` |
| `cli:onboarding/prompts.py:152`, `cli:tui/screens/wizard.py:139,224,473` | Replaced by the provider list (PRs 5 and 6) |
| `llm/providers/openai/catalog.py:38`, `anthropic/catalog.py:32` | Stay: they only need a key to fetch a list |
| `cli:commands/builtins.py:846-857`, `redact.py:76-80` | Stay: they show or hide values |

## Where a provider is guessed from a model name today

| Place | After (all PR 2) |
|---|---|
| `llm/capabilities.py:26` `provider_of_model` | Stays. New `model_owner` wraps it |
| `core/config.py:117-123` `compatible_model` | Third argument |
| `core/config.py:791,857,936` (reflection, summary, agent) | Use the third argument |
| `runtime/runner.py:669-680`, `switch_model` at `:1078` | Explicit provider |
| `graph/graph.py:208,218` `_extraction_llm` | `model_owner` |
| `cli:commands/session.py:489`, `:561-566`, `:676-698` | Same rules as the runner |

Near these, and wrong for the same reason: `graph.py:106,187,213,587` use `profile.model` without any check, `core/thread_titles.py:49` the same, `session.py:599,650` call `get_default_model()` without a provider, `flavour_apply.py:80` drops the flavour's provider, `tui/app.py:2988` drops the chosen one. PR 2 fixes them. `builtins.py:714` (`/think` reads OpenRouter's list) is PR 4, and `builtins.py:926-944` (`/settings` is OpenRouter only) is PR 5.

---

# PR 1: catalog, ready, safe file

Branch `feat/f61-1-catalog`. The user sees nothing new.

### Task 1: the catalog

**Files:** Create `core:llm/catalog.py`. Modify `cli:onboarding/validate.py` (its `_CHECK` addresses come from the catalog). Test: `tests/test_provider_catalog.py`.

**Interfaces, produces:**

- `CatalogEntry`, as in section 4.1, plus `bearer: bool = False` (correction 1)
- `CATALOG: tuple[CatalogEntry, ...]`, the seven rows of 4.2 in that order
- `catalog_entry(provider_id: str) -> CatalogEntry | None`
- `catalog_key_names() -> frozenset[str]`

Shapes: `models` is `deepseek`, `opencode`, `opencode`, `ollama` for the last four. `models_url` is the address in 4.2. For Ollama both `check` and `models_url` are `/api/tags`, a path on the server's root, and `ask_address=True`. Notes are the ones in 7.1. Ollama's group is `local`, the rest `popular`.

- [ ] **Step 1: Write the failing tests**

```python
def test_catalog_rows():
    # ids in order; unique; only opencode-zen and opencode-go share key_env ("OPENCODE_API_KEY")
    # every base_url, key_url, check, models_url with a host is https, except ollama's http://127.0.0.1:11434/v1
    # only deepseek has suggested_model ("deepseek-flash"); builtin is true for exactly the native three
    # builtin rows use the names in env_store.PROVIDER_ENV; bearer is true for exactly zen and go
def test_keyless_rows_have_no_key_name(): ...   # sign_in == "none" <=> key_env == ""
def test_catalog_imports_no_config_and_no_sdk(): ...  # subprocess: sys.modules has no ziro.core.config, httpx, langchain
```

- [ ] **Step 2: Run** `uv run pytest tests/test_provider_catalog.py -q`. Expected: FAIL, no module.
- [ ] **Step 3: Implement.** Plain data, no functions that build addresses.
- [ ] **Step 4: Run** again with `tests/test_onboarding_validate.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(llm): provider catalog (#331)`

### Task 2: the file

**Files:** Modify `core:llm/custom.py:50-123`, `core:fs/models.py:16`, `core:config_doctor/checks.py` (beside `check_data_location`, `:671`), `core:config_doctor/effects.py`. Test: `tests/test_custom_providers.py`, `tests/test_custom_wizard_commit.py`, `tests/test_config_doctor.py`.

**Interfaces, produces (all in `llm/custom.py`):**

- `class ProvidersFileError(ValueError)`. Its text names the file.
- `update_custom_providers(change: Callable[[dict[str, dict]], None]) -> None`: read, change, write, all under `file_lock(path)`. Raises `ProvidersFileError` when the file exists but is not a JSON object. A missing file is `{}`.
- `save_custom_provider(label, *, style, base_url, headers, models, catalog: str = "", context_length: int | None = None) -> None`. It leaves out the two new fields when they are empty. It writes the label's entry whole, as today.
- `remove_custom_provider(label: str) -> bool`
- `linked_entry(label: str) -> CatalogEntry | None`: the catalog row when the file's entry has `catalog` equal to its own label and the row is not builtin. Everything else is the user's own entry, and so is an unknown value.
- `check_custom_providers() -> list[Issue]` in `checks.py`, called where `check_data_location` is.

Decisions:

- Write with `atomic_write_text(path, text, secret=True)`. Extra headers can hold a credential.
- `load_custom_providers` stays tolerant, and reads with `read_text_retry`, so a Windows reader that meets a replace does not see an empty file. It also drops entries that are not objects.
- `commit_custom_provider` refuses a **new** label that is a catalog id: "'deepseek' is in the provider list. Pick it there, or use another name." An entry that is already there may be saved again.
- Key name clash (4.5) for a new label, in `key_name_conflict(label: str, key_env: str, base_url: str) -> str | None`. It returns the other label when that one uses the same key name on another host. Hosts of the native three count too: a label `OpenAI` would otherwise read `OPENAI_API_KEY`. `commit_custom_provider` uses it now, `/login` in PR 5.
- Doctor: not valid JSON (error, effect "No custom provider loads."), an entry that is not an object (warning), a linked entry whose `base_url` differs from the row, except for `ask_address` (warning: "the address differs from ziro's list; run `ziro login <id>` to update it"). Until PR 5, leave out the command.

- [ ] **Step 1: Write the failing tests**

```python
def test_broken_file_is_refused_and_left_alone():   # b"{oops": ProvidersFileError names the path; bytes unchanged
def test_list_instead_of_object_is_refused(): ...
def test_two_writers_keep_both_entries():           # two processes, 20 saves each of their own label -> both there
def test_saved_entry_matches_the_spec():            # the JSON of 4.4, key for key
def test_old_files_load_the_same():                 # every example of today's tests: same spec, no catalog link
def test_link_needs_the_same_label():               # {"x": {"catalog": "deepseek"}} and catalog "nope" -> own entry
def test_form_refuses_a_catalog_id_and_a_shared_key_name():
    # "deepseek"; "OpenAI" on another host; "OpenCode" on opencode.ai beside zen is fine
def test_file_is_on_the_fixed_deny_list():          # fs read of custom_providers.json refused in a home named "x"
def test_doctor_reports_the_file(): ...             # the three cases above, and a clean file gives nothing
```

- [ ] **Step 2: Run** the three files. Expected: FAIL.
- [ ] **Step 3: Implement.** After the deny list change, run `uv run ziro schema --check` and write the schemas if they drift. Look for copies of the list in `skills/configuring-ziro-agents/` and `apps/docs/guides/shell-and-files.mdx`.
- [ ] **Step 4: Run** again, on Windows too. Expected: PASS.
- [ ] **Step 5: Commit** `feat(llm): safe writes and catalog links in custom_providers.json (#331)`

### Task 3: ready, keyless, live registry, defaults

**Files:** Modify `core:state/env_store.py:59,108,175,250`, `core:llm/custom.py:126-310`, `core:llm/registry.py:68`, `core:core/config.py:76,93`, `core:subagents/routes.py:48`, `core:subagents/orchestrator.py:338-366`. Test: `tests/test_provider_ready.py` (new), `tests/test_env_store_providers.py`, `tests/test_subagent_routes.py`.

**Interfaces, produces:**

- `provider_ready(label: str, store: SecretStore | None = None) -> bool` in `llm/custom.py`, exactly the table in section 6. An unknown label is not ready.
- `provider_env(label)`: for a linked entry, `"key"` is the row's `key_env` and `"model"` keeps the derived name (`OPENCODE_GO_MODEL`). A linked Ollama gives `"key": ""`.
- `provider_key_names()` leaves out `""`. `provider_api_key` and `resolve_api_key` return `""` for an empty name without asking a store.
- `NO_KEY = "no-key"` in `llm/custom.py`. `CustomConnection.resolve` returns it as `api_key` for a linked entry with `sign_in="none"`, and never looks up a key.
- `sync_custom_provider(label: str) -> None` in `llm/custom.py`: reads the file again, then **replaces** the live entry, or removes it when the file has none. It deletes that label's model cache file and calls `note_credentials_changed()`. For a builtin label it only does the last one.
- `note_credentials_changed() -> None` and `credentials_generation() -> int` in `llm/registry.py`.

Decisions:

- `register_custom_providers` keeps skipping labels that are there. Only `sync_custom_provider` replaces. `commit_custom_provider` calls it in place of `register_custom_providers`.
- `available_providers` iterates over `list(_PROVIDERS.items())`, because another thread can now add or remove a label.
- `_GRAPH_CACHE`'s key gets `credentials_generation()` **at the end** (`cached_key[5]` and `[6]` are read by position). The loop at `:345` also drops entries of another generation, so an old key does not stay in memory. A running child keeps its own graph.
- `default_provider` with nothing set: the first native with a key, then the first entry in file order that is ready and has a model (`<STEM>_MODEL` or the first of `models`), then `openrouter`. When the variable is set, nothing changes in this PR.
- `credentialed_instances` also needs a model for a linked entry (correction 3).
- `get_default_model`: `<STEM>_MODEL`, then `PROVIDER_DEFAULT_MODEL`, then the first of the entry's `models`. After that `""` for a linked entry, and OpenRouter's name for anything else, as today.
- `missing_provider_key` returns the key name as today. When there is none, or the key is there but the provider is not connected, it returns the label. Callers print "error: deepseek is not configured."

- [ ] **Step 1: Write the failing tests**

```python
def test_ready_table():             # each row of section 6, with and without key and entry
def test_exported_deepseek_key_alone_is_not_ready(): ...            # D4; also not in credentialed_instances
def test_ollama_route_without_a_key(): ...                          # linked + models -> in credentialed_instances
def test_openai_key_never_reaches_ollama(monkeypatch):
    # OPENAI_API_KEY exported; build_adapter("ollama", model="m"): client key == "no-key"
def test_key_names_of_linked_entries():  # zen and go -> OPENCODE_API_KEY, models OPENCODE_ZEN_MODEL / OPENCODE_GO_MODEL
def test_changed_address_without_restart():                         # save, sync, build_adapter -> new base_url
def test_removed_entry_leaves_the_registry(): ...
def test_child_graph_is_rebuilt_after_a_credential_change():        # same spawn twice, sync between -> two get_llm calls
def test_default_provider_falls_to_a_ready_entry(): ...             # no native key, zen with a model -> opencode-zen
def test_connected_without_a_model_is_no_default_and_no_route(): ...
def test_default_model_is_the_entrys_first(): ...                   # never "google/gemini-2.5-flash-lite" for a linked entry
def test_untrusted_project_changes_nothing():
    # project with provider settings, .env, custom_providers.json -> same default_provider, same registry
```

- [ ] **Step 2: Run** the three files. Expected: FAIL.
- [ ] **Step 3: Implement.** `env_store` imports `linked_entry` inside functions, as `provider_key_names` does.
- [ ] **Step 4: Run** again with `tests/test_provider_env_helper.py tests/test_provider_routing.py tests/test_provider_model_coupling.py tests/test_onboarding_flow.py`, and `uv run mypy .`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(llm): provider_ready, keyless providers and a live registry that replaces (#331)`

**An older ziro with the new file.** It reads the five old fields and ignores `catalog` and `context_length`. When it adds its own entry, it keeps the others whole. DeepSeek works as before. Zen and Go look for `OPENCODE_ZEN_API_KEY` and `OPENCODE_GO_API_KEY`, and Ollama needs a dummy key again. Pin the fields it reads: `test_saved_entry_matches_the_spec` checks that all five are always written.

---

# PR 2: provider and model stay together

Branch `feat/f61-2-pairs`. Needs nothing from PR 1, but sits on it. Build it on top of F62 PR 2.

### Task 4: the rules in core

**Files:** Modify `core:llm/capabilities.py:26`, `core:core/config.py:106,769-800,835-866,920-936`, `core:runtime/runner.py:663-710,1078,1531`, `core:graph/graph.py:95-118,180-230,580-592`, `core:core/thread_titles.py:49`, `core:core/flavour_apply.py:80`. Test: `tests/test_provider_model_coupling.py`, `tests/test_runner_coupling.py`, `tests/test_graph_pair.py` (new).

**Interfaces, produces:**

- `model_owner(model: str, active: str) -> str` in `llm/capabilities.py`: `active` when it is not one of the native three, else `provider_of_model(model) or active`.
- `compatible_model(pinned: str | None, provider: str, named_with: str | None = None) -> str`. In this order: a tier token returns its resolved model as it is; `named_with == provider` returns `pinned`; a different `named_with` returns the provider's default; `None` guesses as today.
- `TurnRunner.switch_model(self, model: str, provider: str | None = None, *, source=None, approve=None)`. It always sets `provider_override`, to `provider or model_owner(model, self.active_provider)`.
- `TurnRunner.rebuild_for_model(self, model: str, provider: str | None = None)`
- `_active_pair(profile, model, provider, secret_store) -> tuple[str, str]` in `graph.py`, used at the four places that do `model or profile.model or get_default_model(...)`. `profile.model` goes through `compatible_model(profile.model, prov, profile.provider)`.

Decisions:

- `get_agent_llm` and `_resolve_provider_model` pass `profile.provider` as `named_with`.
- `get_summary_llm` and `get_reflection_llm`: a model from the settings is guessed as today. The `model` argument is passed with `named_with=provider`, so the chat's pair is used as it is. With `provider=None`, they guess.
- `_extraction_llm`: `ref.provider or model_owner(ref.model, active_provider)`.
- `maybe_title_thread` passes `profile.model` only through `compatible_model` with the profile's own provider.
- A flavour passes `manifest.provider` with its model.
- `Agent.use_model(model)` keeps its signature.
- **One small change between the native three:** an agent that names `provider: anthropic` and a model name ziro does not know, used on OpenAI, now gets OpenAI's default. Today the unknown name is sent to OpenAI.

- [ ] **Step 1: Write the failing tests.** Use a fake registry label `opencode-zen`.

```python
@pytest.mark.parametrize("model", ["claude-sonnet-5", "gpt-5", "vendor/slug"])
def test_model_on_a_gateway_stays(model): ...        # switch_model -> ("opencode-zen", model), stored with the thread
def test_model_between_native_providers_is_guessed_as_today(): ...   # on anthropic, "gpt-4o" -> openai; also after a resume
def test_explicit_provider_wins(): ...               # switch_model("claude-x", "anthropic") while on zen
def test_agent_that_names_both_keeps_both(): ...     # provider zen, model claude-x -> kept
def test_tier_result_is_not_guessed(): ...           # OPENCODE_ZEN_EXECUTION_MODEL=claude-x -> claude-x
def test_summary_and_reflection_keep_the_pair(): ... # zen + claude-x; summary_model "gpt-4o-mini" on zen -> zen's default
def test_build_graph_pairs_an_agent_pin_with_another_provider(): ... # no model passed: compaction, reflect, extract agree
def test_pair_survives_restart_and_resume(): ...
def test_flavour_model_goes_to_the_flavours_provider(): ...
```

- [ ] **Step 2: Run** the three files. Expected: FAIL.
- [ ] **Step 3: Implement.** A test that asserts `provider_override is None` after `/model` is now wrong: change the assertion and say so in the PR.
- [ ] **Step 4: Run** again with `tests/test_agent_profile_provider.py tests/test_subagent_routes.py tests/test_compaction_provider_window.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(llm): a model chosen on a gateway stays on it (#331)`

### Task 5: the REPL and the TUI

**Files:** Modify `cli:commands/session.py:387,442-489,544-612,645-700`, `cli:tui/app.py:2988`. Test: `tests/test_session_coupling.py`, and fakes of `rebuild_for_model` in `tests/test_flavours.py`, `test_commands.py`, `test_thinking.py`, `test_hooks_model_switch.py` and `test_queue_hosts.py`.

**Interfaces, consumes:** Task 4. **Produces:** `ChatSession.rebuild_for_model(self, model: str, provider: str | None = None, *, source=None, approve=None)`, the same rules as the runner.

- `rebuild_for_effort` and `turn_overrides` use `get_default_model(self.active_provider)`.
- `switch_thread` uses a stored pair as it is, and `compatible_model(profile.model, provider, profile.provider)` without one.
- `/settings` in the TUI passes the provider that the screen worked on with the model.

- [ ] **Step 1: Write the failing tests:** each test of Task 4 that names a switch, a resume or an agent change, once more on `ChatSession`. Use one shared parameter list, so the two front-ends cannot drift. Add `test_think_on_a_gateway_keeps_the_model`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** again, and `uv run mypy .`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(cli): the REPL and /settings keep provider and model together (#331)`

---

# PR 3: which key is used

Branch `feat/f61-3-key-order`, on top of PR 1 (it uses `note_credentials_changed` and `catalog_key_names`). **This PR can change which account pays.** Its description needs a "Release note" paragraph that says so, and names headless runs, which show no notice.

### Task 6: where a key comes from, and the new order

**Files:** Modify `core:state/env_store.py:133-235`, `cli:secrets_store.py:366-400`, `tests/conftest.py` (reset the record). Test: `tests/test_key_origin.py` (new), `tests/test_secret_store.py`.

**Interfaces, produces in `env_store.py`:**

- `KeyOrigin = Literal["exported", "home", "project"]`
- `env_origin(name: str) -> KeyOrigin | None`: where the value now in `os.environ` came from. `None` when unset.
- `home_env_value(name: str) -> str`: read from the home's `.env` itself, cached by path, mtime and size.
- `write_env_file(updates: dict[str, str], path: Path | None = None) -> Path`: changes the file only, never `os.environ`. An empty value removes the name. Under `file_lock`. `persist_env` uses it for its file part, and keeps its own behaviour.

**Produces in `cli:secrets_store.py`** (`key_source()` at `:75` is taken, it means the data key):

- `@dataclass(frozen=True) class Credential: kind: Literal["stored", "home", "project", "exported"]; source: str = ""`. `source` is the name in `ZIRO_SECRET_STORES`, only for `stored`.
- `credential_source(name: str) -> Credential | None`: the winner in the order of section 5.

Decisions:

- `_load_env_files` compares `os.environ` before and after each `load_dotenv`, and records new names with the value and the origin. The nearest `.env` of a source checkout counts as `project`.
- `env_origin` trusts the record only while the value is still the same. An unrecorded value that equals the home's `.env` value is `home`. Everything else is `exported`.
- `CliSecretStore.get`: for a name in `provider_key_names()`, each source, then `home_env_value`, then `os.environ`. For any other name, the environment first, as today.
- **`os.environ` is never changed by reading a key.** An exported value stays there for child processes. The stored value is not copied into it.
- `EnvSecretStore`, `ChainSecretStore` and a host's store do not change.

- [ ] **Step 1: Write the failing tests**

```python
def test_order_for_provider_keys():      # (stored, home, exported) -> stored; (-, home, exported) -> home; (-, -, exported)
def test_sources_keep_their_order(): ... # ZIRO_SECRET_STORES=vault,file: vault first
def test_other_names_keep_the_environment_first(): ...               # LANGFUSE_SECRET_KEY, an MCP key
def test_sdk_store_and_default_are_unchanged(): ...
def test_origin_of_each_layer(): ...     # exported before the load / home .env / trusted project .env
def test_loading_twice_keeps_the_origin(): ...                       # load_env_layers runs many times
def test_inherited_home_value_is_not_exported(): ...                 # env set before load, same value in home .env -> "home"
def test_home_wins_over_a_trusted_project(): ...
def test_credential_source_names_the_store(): ...
def test_two_homes_at_the_same_time(): ...                           # two subprocesses, two keys
def test_write_env_file_leaves_the_environment_alone(): ...          # also with a second writer: both names survive
```

- [ ] **Step 2: Run** the two files. Expected: FAIL.
- [ ] **Step 3: Implement.** Four tests in `test_secret_store.py` pin the old order: `test_get_secret_env_wins_and_unreadable_reads_unset` (`:84`), the ones at `:94` and `:108`, and `test_sources_are_read_in_order_after_env` (`:207`). Give each a provider key case (new order) and another name (old order). Do not delete one.
- [ ] **Step 4: Run** again with `tests/test_sdk_secret_store.py tests/test_onboarding_env_store.py tests/test_custom_wizard_commit.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(secrets)!: a login stored in this home wins over an exported key (#331)`

### Task 7: writing and deleting

**Files:** Modify `cli:secrets_store.py`, `cli:cli/secrets.py:29-75` and its `set` and `delete`, `cli:commands/builtins.py:861`, `core:state/env_store.py:155-163`. Test: `tests/test_credential_write.py` (new), `tests/test_secret_store.py`.

**Interfaces, produces in `cli:secrets_store.py`:**

- `sign_in_blocker(name: str, *, can_prompt: bool = True) -> str | None`. The two texts of section 5, and with `can_prompt=False` the one of correction 11.
- `save_credential(name: str, value: str) -> Literal["store", "env"]`. Raises `SecretStoreError`.
- `delete_credential(name: str) -> bool`: from the `file` store and the home's `.env`. True when something was deleted.

Decisions:

- `save_credential` stops on a blocker. It writes the store first. It then removes a copy from the home's `.env`.
- It writes to `.env` only when all of these hold: the data key should come from the keyring (`key_source() == "keyring"`), `store_available()` is false, and the home has no `secrets.enc`. `store_available()` alone is not enough: it is also false for `ZIRO_SECRETS_KEY_SOURCE=env` without a key. Any other store error is raised, and nothing is written.
- `os.environ` loses the name only when `env_origin(name) == "home"`. Ask before the file changes.
- Both call `note_credentials_changed()` (PR 1).
- `/secrets set` and `delete`, `ziro secrets set`, `delete` and `migrate`, and the secret branch of `persist_env` follow the same rule for `os.environ`. `persist_env` keeps its fallback to `.env` for the old screens. PR 6 removes its last key caller.
- `ziro secrets set` keeps working for any name.

- [ ] **Step 1: Write the failing tests**

```python
def test_sign_in_and_out_brings_the_exported_key_back(): ...  # get: exported -> stored -> exported
def test_home_env_value_leaves_the_environment_with_the_key(): ...
def test_locked_store_writes_nothing(): ...     # keyring refuses: raises; .env and secrets.enc unchanged
def test_no_credential_store_uses_env_file(): ...             # "env"; file mode 0600 on Linux
def test_existing_store_without_keyring_is_not_bypassed(): ...      # secrets.enc there, keyring gone -> raises
def test_blockers():     # exact texts; ZIRO_SECRET_STORES=vault / vault has the key / passphrase not entered, TUI
def test_secrets_delete_keeps_an_exported_key(): ...          # correction 6, REPL and terminal
def test_marker_key_is_in_no_log_or_error(caplog): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** - [ ] **Step 4: Run**, on Windows too. Expected: PASS.
- [ ] **Step 5: Commit** `feat(secrets): a write path for sign-in that reports store errors (#331)`

### Task 8: redaction, notice, doctor, docs

**Files:** Modify `core:redact.py:63-87`, `core:core/ui_prefs.py`, `cli:secrets_store.py:492,510`, `cli:tui/app.py:515`, `cli:main.py:551`, `AGENTS.md` (the F57 bullet), `apps/docs/reference/environment.mdx:10-17`, `apps/docs/guides/configuration.mdx:171-178,225`. Test: `tests/test_secret_store.py`, `tests/test_key_notice.py` (new).

**Interfaces, produces:**

- `overridden_keys() -> list[tuple[str, str]]` in `cli:secrets_store.py`: `(label, key name)` where a stored or home key wins over a **different exported** one.
- `key_override_notice() -> tuple[str, list[str]] | None`: the text for providers not shown yet, and their labels.
- `key_notices_shown() -> set[str]`, `mark_key_notices_shown(labels: list[str]) -> None` in `ui_prefs.py`, key `key_override_notices`.

Decisions:

- The redactor's names stay as they are, plus `catalog_key_names()`. For provider and catalog key names it hides three values: the winner, the one in `os.environ` and the home's `.env` value. `provider_key_names()` does not grow.
- The notice is the text in section 5, with `ziro secrets delete <NAME>` until PR 5. It is marked when it is shown, not when it is built. Headless runs never ask for it.
- Doctor, each run: stored or home over exported, and home over project. Both warnings, without a value.

- [ ] **Step 1: Write the failing tests**

```python
def test_both_keys_are_redacted(): ...               # stored and exported differ: neither is in a log line or a tool result
def test_unconnected_catalog_key_is_redacted(): ...  # exported DEEPSEEK_API_KEY, no entry
def test_notice_once_per_home_and_provider(): ...    # exact text; second start: None; another home: again
def test_no_notice_when_the_values_are_equal_or_from_env_files(): ...
def test_headless_shows_no_notice(): ...
def test_doctor_lists_overridden_keys(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** - [ ] **Step 4: Run** with `uv run mypy .`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(secrets): redact both keys, tell the user once, and the doctor check (#331)`

By hand, no real key: store `made-up-key-stored-1`, export `made-up-key-exported-2`, start the TUI and the REPL, and read the notice and `ziro config doctor`. Delete the scratch home after.

---

# PR 4: model lists, limits and adapters

Branch `feat/f61-4-models`. Needs PR 1 and **F62 PRs 1 and 2**. **Needs owner keys: run Checks A and B before it merges.**

### Task 9: the lists

**Files:** Create `core:llm/catalog_models.py`. Modify `core:llm/custom.py` (`register_custom_providers` and `sync_custom_provider` use it for linked entries), `core:llm/models.py`. Test: `tests/test_catalog_models.py`, `tests/test_compaction_provider_window.py`.

**Interfaces, produces:**

- `class GatedSource(CapabilitySource, Protocol)` in `llm/models.py`, with `efforts(self, model: str) -> frozenset[str]` and `thinks_by_default(self, model: str) -> bool`. `ProviderSpec.gate: GatedSource | None = None`.
- `class CatalogCapabilities` in `catalog_models.py`, a `GatedSource` with `answers_from = "catalog"`: `__init__(self, entry: CatalogEntry, *, base_url: str, key_env: str, models: list[str], context_length: int | None, transport: httpx.BaseTransport | None = None)`
- `ModelInfo` (frozen): `id: str`, `context: int | None`, `max_output: int | None`, `modalities: frozenset[str] | None`, `tools: bool | None`, `efforts: frozenset[str]`
- `CatalogCapabilities.models() -> list[ModelInfo]`, for the pickers in PRs 5 and 6
- `ollama_running_context(base_url, model, *, transport=None) -> int | None` and `ollama_load(base_url, model, *, transport=None) -> bool` (`POST /api/generate` with only the model)

| Shape | Mapping |
|---|---|
| `deepseek` | `context_window`, `max_output_tokens`, `input_modalities`, `effort.supported_levels`. Thinks by default |
| `opencode` | `limit.context`, `limit.output`, `capabilities.tools.supported`, `capabilities.reasoning.effort`. `modalities.input` holds types like `image/png`: keep the part before `/`. Skip an item with a `type` other than `chat`, and one whose prices are all 0. An item without `type` and `cost` stays: the API sends bare items when its own source is down |
| `ollama` | `/api/tags`, then `/api/show` for each, four at a time. Skip a model without `completion`. `tools`, `vision` and `thinking` come from `capabilities`. With `thinking`, the levels are low, medium and high |

Decisions:

- Ollama's context: `/api/ps`, then the saved `context_length`, then 32768. Never above the model's own `*.context_length`. Output limit: a quarter of that (correction 10).
- Cache: memory plus `catalog_<id>_models.json` in the user data folder, 24 hours. It is a new name, because an older ziro expects a plain list in the old file. Ollama: memory only, 30 seconds, also for "no answer". Timeouts: 5 s, and 2 s for Ollama. No redirects.
- A failed read uses the entry's `models`, with unknown limits. So does a missing key, without a request.
- The key goes in `Authorization: Bearer`. Every error ends in the fallback, with a log line that has the status only.
- The user's own entries keep `CustomCapabilities`.

- [ ] **Step 1: Write the failing tests** with JSON copied from the docs pages in section 4.3.

```python
def test_deepseek_fields(): ...       # deepseek-flash: 1048576 / 393216 / text+image / {low, high, max}
def test_opencode_hides_free_and_non_chat_models(): ...
def test_opencode_bare_items_stay(): ...
def test_ollama_context_order(): ...  # ps 4096 -> 4096; saved 65536 -> 65536; neither -> 32768; max 8192 -> 8192
def test_small_ollama_window_leaves_room(): ...   # 4096: resolve_output_budget == 1024
def test_ollama_is_asked_again_after_30_seconds(): ...
def test_failed_read_uses_the_entry(): ...        # 500, timeout, bad JSON, a redirect that is not followed
def test_route_capabilities_come_from_the_list(): ...  # model_capabilities("deepseek-flash", "deepseek").sources
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** - [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(llm): model lists for DeepSeek, OpenCode and Ollama (#331)`

### Task 10: the adapters use them

**Files:** Modify `core:llm/registry.py:109-160`, `core:llm/adapter.py:54-100,137` and `build` in `core:llm/providers/{openai,anthropic}/adapter.py`, `core:llm/custom.py:229-262`, `core:core/config.py` (summary, reflection), `core:hooks/cc.py:1131`, `cli:commands/builtins.py:714`, `core:lsp/server.py:138`. Create `core:core/version.py`. Test: `tests/test_gated_adapters.py` (new), `tests/test_session_headers.py`, `tests/test_anthropic_adapter.py`, `tests/test_openai_provider.py`.

**Interfaces, produces:**

- `LLMAdapter.build(..., gate: GatedSource | None = None)` on all three adapters. OpenRouter's ignores it. `build_adapter` passes it only when `spec.gate` is set, so fakes and other adapters with the old signature keep working.
- `ziro_version() -> str` in `core/version.py`, lifted from `_client_version` in `lsp/server.py`.
- The header placeholder `{session_hash}`, filled with `cache_routing_key(config, fallback_id)`.

Decisions:

- With a gate, the clamp uses `gate.efforts(model) | {"off"}`, and every `catalog.supports_parameter`, `_CAPS`, context and output lookup in the adapter reads the gate. Without one, nothing changes. So the native three and the user's own entries send what they send today.
- Anthropic style with a gate: a level sends `thinking: {"type": "adaptive"}` and `output_config.effort`. `"off"` and `"none"` send `thinking: {"type": "disabled"}` when the model thinks by default. An empty level sends nothing.
- `get_summary_llm`, `get_reflection_llm` and `_prompt_llm` pass `reasoning_effort="off"` (correction 9).
- `gateway_session_headers` returns `{"x-opencode-session": "{session_hash}", "User-Agent": "ziro/<version>"}` for every `opencode.ai` host. A header the user wrote wins, also in another letter case. The hash does not depend on `routing_hints`.
- A linked row with `bearer` adds `Authorization: Bearer <key>` in `CustomConnection.resolve`. The SDK also sends `x-api-key` with the same key to the same host.
- `/think` warns from the facade in `llm/capabilities.py` for the active provider, not from OpenRouter's list.

- [ ] **Step 1: Write the failing tests** on the finished payload, without network.

```python
def test_deepseek_levels():        # high -> adaptive + effort high; medium -> low; off -> {"type": "disabled"}; "" -> no key
def test_ollama_model_without_thinking_gets_no_level(): ...
def test_summaries_do_not_think_on_deepseek(): ...            # and the OpenRouter, OpenAI, Anthropic payloads are unchanged
def test_own_entries_and_native_providers_send_the_same_as_before(): ...   # payload snapshots from master, all three adapters
def test_opencode_headers():       # Bearer, ziro/<version>, x-opencode-session is 32 hex characters
def test_raw_thread_id_is_not_sent_to_opencode(): ...         # thread "job::some-user::1" is in no header
def test_user_written_thread_id_header_is_kept(): ...
def test_rebuilt_adapter_keeps_the_gate(): ...                # lower_effort_adapter, raise_max_tokens_adapter
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** Update the two rows of `test_session_headers.py:35`.
- [ ] **Step 4: Run** the four files, `tests/test_anthropic_cache.py`, F62's adapter tests, and `uv run mypy .`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(llm): adapters follow the limits of the provider in use (#331)`
- [ ] **Step 6: Run Checks A and B.** Write the result for each provider in the PR. Update `AGENTS.md:452`.

---

# PR 5: login in the terminal

Branch `feat/f61-5-login`. Needs PRs 1 to 4. Real keys are useful here, for free requests only.

### Task 11: rows and checks

**Files:** Create `cli:onboarding/login.py`. Modify `cli:onboarding/validate.py` (thin wrapper, then delete it with its last caller in PR 6). Test: `tests/test_login_steps.py`.

**Interfaces, produces in `cli:onboarding/login.py`:**

- `@dataclass(frozen=True) class ProviderRow: label: str; name: str; group: Literal["connected", "popular", "local", "other"]; status: str; note: str; own_entry: bool; this_chat: bool; is_default: bool`
- `provider_rows(active: str | None = None) -> list[ProviderRow]`. The order, groups and texts of section 7.1. `status` is empty when not connected. No network. It can touch the keyring, so a UI calls it in a thread.
- `GROUP_TITLES: dict[str, str]` with "Connected", "Popular", "On this computer", "Other"
- `clean_key(text: str) -> str | None`: trims spaces, line breaks and one pair of quotes. `None` when empty, or with a space or a non-ASCII character inside.
- `@dataclass(frozen=True) class CheckResult: ok: bool; message: str; save: Literal["yes", "on_repeat", "no"]; models: tuple[ModelInfo, ...] = ()`
- `async check_sign_in(entry: CatalogEntry, *, key: str = "", base_url: str = "", transport: httpx.AsyncBaseTransport | None = None) -> CheckResult`
- `ollama_address(text: str) -> str`: section 7.3 step 1. Raises `ValueError` with a text for the user. Returns the root, without `/v1`.
- `address_warning(base_url: str) -> str`: the sentence of section 11 for plain `http` to another computer, else `""`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(...)   # every row of 7.8: status, exact message, save
def test_check_results(): ...
def test_check_follows_no_redirect_and_stops_after_8_seconds(): ...
def test_odd_pasted_keys(): ...          # " k\n" and '"k"' -> "k"; "a b", "kéy" -> None, and no request was made
def test_body_is_never_in_the_message(): ...            # the answer repeats the key: it is not in message or log
def test_rows_order_and_marks(): ...     # connected first; this chat; default; using NAME; your own entry; sign in again
def test_own_entry_with_a_catalog_label_is_shown_as_own(): ...
def test_ollama_address(): ...           # trailing /v1 and /api; user:pass@; ftp://; an IPv6 host
def test_ollama_models_without_tools_are_last(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** Style of the headers per row: Bearer, except `x-api-key` and `anthropic-version` for Anthropic.
- [ ] **Step 4: Run.** Expected: PASS. - [ ] **Step 5: Commit** `feat(cli): provider rows and sign-in checks (#331)`

### Task 12: saving and signing out

**Files:** Modify `cli:onboarding/login.py`, `core:llm/custom.py` (`commit_custom_provider`). Test: `tests/test_login_steps.py`.

**Interfaces, produces:**

- `class SignInError(Exception)`: the text for the user.
- `blocked(entry: CatalogEntry, *, can_prompt: bool) -> str | None`: `sign_in_blocker` (Task 7), then an own entry with this label, then `key_name_conflict` (Task 2).
- `offered_key(entry: CatalogEntry) -> Literal["saved", "exported"] | None`: the offers of section 7.2.
- `save_sign_in(entry: CatalogEntry, *, key: str | None, base_url: str = "", models: Sequence[str] = (), context_length: int | None = None) -> None`. Order: key, entry, `sync_custom_provider`. `key=None` keeps the saved or exported key and writes none. A native provider writes the key only.
- `save_default_pair(label: str, model: str) -> None`: puts the model first in the entry, then `ZIRO_LLM_PROVIDER` and the model variable through `persist_env`.
- `save_own_provider(*, label, style, base_url, api_key, extra_headers_json, models_csv) -> None`: for "Something else". Core's `validate_custom_provider(...) -> dict` is split out of `commit_custom_provider`, which stays for other callers.
- `@dataclass(frozen=True) class SignOutPlan: label: str; key_env: str; labels: tuple[str, ...]; question: str; refusal: str = ""`
- `plan_sign_out(label: str) -> SignOutPlan` and `sign_out(plan: SignOutPlan, *, active: str | None = None) -> str`, which returns the text of section 7.7.
- `mark_refused(label: str) -> None`, for this process. `save_sign_in` clears it.

Decisions:

- DeepSeek's `models` are all ids from its list, the picked one first. Zen, Go and Ollama hold the picked one. Before a pick, `models` is `["deepseek-flash"]` or `[]`.
- Signing in again keeps a saved model of that provider.
- Sign-out removes linked entries that share the key (Zen and Go). Own entries stay, and are named in the question. If `delete_credential` fails, no entry is removed and the error is shown.
- If the default provider is in `labels` and no longer ready, `ZIRO_LLM_PROVIDER` is cleared.

- [ ] **Step 1: Write the failing tests**

```python
def test_write_order(): ...              # record the calls: key, entry, registry; the default pair only from save_default_pair
def test_refused_store_writes_nothing(): ...
def test_entry_refused_after_key_saved_can_be_retried(): ...  # broken file: error names it, not ready; fixed file: works
def test_go_after_zen_offers_the_saved_key(): ...
def test_use_exported_copies_no_key(): ...
def test_sign_in_again_keeps_the_model(): ...
def test_sign_out_texts(): ...           # every row of 7.7
def test_zen_and_go_sign_out_together(): ...
def test_default_moves_to_the_next_ready_provider(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** - [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(cli): save a sign-in and sign out (#331)`

### Task 13: a chat whose provider is not connected

**Files:** Modify `core:llm/custom.py`, `core:llm/registry.py:56`, `core:state/env_store.py:108`, `core:core/config.py:76`, `core:runtime/runner.py`, `cli:commands/session.py`, `cli:main.py:640-700,1632`, `cli:cli/chat_once.py:236`, `cli:tui/app.py:3873,3945`. Create `core:llm/not_connected.py`. Test: `tests/test_not_connected.py`.

**Interfaces, produces:**

- `class NotConnected(RuntimeError)` and `NotConnectedAdapter(LLMAdapter)` in `llm/not_connected.py`. Every call raises `NotConnected` with the text. `bind_tools` and the uncallable variant return `self`.
- `get_provider(label)`: a catalog id that is not registered gives a spec with that adapter, and a capability source that answers "unknown" to everything without a request. An unknown name still raises `ValueError`.
- `connection_problem(provider: str, model: str | None, store: SecretStore | None = None) -> str | None` in `llm/custom.py`. The text of 7.7, or the one of correction 3.
- `headless_problem(agent: str | None, thread_id: str | None, model: str | None) -> str | None` in `core/config.py`. It replaces `missing_provider_key` and its two callers, and looks at the chat's stored pair too. Text: "DeepSeek is not connected. Run `ziro login deepseek`." For a native provider: "OPENROUTER_API_KEY is not set. Run `ziro login openrouter`, or export the key."
- `hold_pair() -> None` (store the active pair with the chat) and `async rebind() -> None` (build the adapter and the graph again for the same pair, store nothing), on both `TurnRunner` and `ChatSession`.
- `login_refused(exc: BaseException, provider: str) -> str | None` in `cli:onboarding/login.py`: for a 401 anywhere in the cause chain of a connected provider. It calls `mark_refused` and returns the sentence at the end of 7.8.

Decisions:

- The front-ends check `connection_problem` before a turn starts. The REPL does it in `_process` before `TurnScope`, the TUI when a line is sent (the text stays in the input) and again in `_drive` for queued lines and wakes. A command still runs.
- Core does not check in `run_turn`. An SDK host may have its own store and its own errors. `NotConnectedAdapter` is the second safety net.
- Sign-out in a chat: wait for the turn, `hold_pair()` when the chat's provider is in `labels`, `sign_out`, `rebind()`. So the old key is in no live adapter.
- `default_provider` returns a catalog id from `ZIRO_LLM_PROVIDER` as it is (correction 5).
- Check how a model error reaches the front-end before placing `login_refused`. The agent node has its own error handling (`graph/nodes.py:813` and around).

- [ ] **Step 1: Write the failing tests**

```python
def test_old_chat_opens_and_waits(): ...       # thread stored ("deepseek", "x"), not connected: opens; the exact text
def test_nothing_is_sent_after_sign_out(): ... # typed line, queued line, wake, title, subagent, summary: transport sees 0 requests
def test_out_and_in_again_keeps_pair_and_history(): ...
def test_native_with_an_exported_key_goes_on(): ...
def test_other_chats_follow_the_default(): ... # correction 2
def test_set_provider_that_is_not_connected_is_named(): ...    # correction 5; "nonsense" still -> openrouter
def test_headless_problem(): ...               # agent pin, --thread pair, default; exit 1; the message has no key
def test_401_in_a_chat(): ...                  # text, and the row says "sign in again"; gone after a new sign-in
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** - [ ] **Step 4: Run** with `tests/test_runner_coupling.py tests/test_tui.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a chat waits when its provider is signed out (#331)`

### Task 14: `ziro login`, `ziro logout` and the REPL

**Files:** Create `cli:cli/login.py`. Modify `cli:main.py:1575` (router), `cli:commands/builtins.py:915-950,2446` (`/login`, alias `connect`, `/logout`, `/settings`), `cli:onboarding/prompts.py:42-200`, `cli:secrets_store.py` (the notice names `ziro logout <label>`), `apps/docs/reference/cli.mdx`, `AGENTS.md`. Test: `tests/test_login_cli.py`, `tests/test_onboarding_prompts.py`, `tests/test_commands.py`.

**Interfaces, produces in `cli:cli/login.py`:**

- `Ask = Callable[[str, bool], str]`: prompt, hidden. Raises `EOFError` to cancel.
- `run_login(provider: str | None, *, ask: Ask, say: Callable[[str], None], active: tuple[str, str] | None = None, model: str = "", address: str = "", use_exported: bool = False, interactive: bool = True) -> tuple[str, str] | None`: the full flow as text. It returns the picked pair. It saves the login, **not** the default pair: the caller does that.
- `run_logout(provider: str | None, *, ask: Ask, say: Callable[[str], None], active: str | None = None) -> bool`
- `login_main(argv: list[str]) -> int`, `logout_main(argv: list[str]) -> int`

Decisions:

- The router calls `load_env_layers()` first. `ziro --home work login` already works, because the home is set before the router.
- Terminal: hidden prompt, or one line from standard input when that is not a terminal. An extra argument is refused with exit 2 and is not repeated. Without a terminal, `--model` is needed unless the catalog suggests one: exit 2. Exit 1 for a refused check, a store error or a broken file. A check that says "on_repeat" is a failure without a terminal.
- REPL: `ask` is `session.repl_input.ask(..., secret=...)` in `asyncio.to_thread`, through `session.pending_coro`, as `_secrets` does (`builtins.py:883`). It never calls `getpass`.
- After a pick in a chat: switch first (`rebuild_for_model(model, provider, source="picker")`), then `save_default_pair`. If a hook refuses the switch, the default does not change either. With no pick on the chat's own provider: `rebind()`.
- REPL setup uses `run_login` for the key and model steps. `/settings` in the REPL opens the same list, and keeps Langfuse and database.
- Until PR 6, the TUI answers `/login` and `/logout` with "Run `ziro login` in a terminal." Without that branch, its fallback would run the REPL handler.
- For Go, one line says that the key must come from a workspace with Go, and that the check cannot tell (7.2). PR 6 shows it too.
- `/login` and `/logout` are `interactive_only`, category `config`. They are not tools. `/login <provider>` opens that provider.

- [ ] **Step 1: Write the failing tests**

```python
def test_login_from_stdin(): ...       # key on stdin, --model; exit 0; pair saved; the key is in no output
def test_exit_codes(): ...             # 0 / 1 refused, store error, broken file / 2 extra argument, no model, unknown provider
def test_key_as_argument_is_not_repeated(): ...
def test_login_in_another_home(): ...  # --home work: the other home's files are unchanged
def test_ollama_login(): ...           # --address; the small window text; context_length saved
def test_list_prints_groups_and_marks(): ...
def test_repl_login_switches_the_chat_and_the_default(): ...
def test_repl_login_uses_the_one_reader(monkeypatch): ...   # getpass.getpass raises if called
def test_refused_switch_keeps_the_default(): ...
def test_first_run_setup_in_the_repl(): ...                 # leaving after the key: login saved, no default pair (P7)
def test_a_model_cannot_call_login(): ...                   # no tool has the name
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on Windows and with `uv run mypy .`. Expected: PASS. Then the by-hand row for PR 5.
- [ ] **Step 5: Commit** `feat(cli): ziro login, ziro logout and /login in the REPL (#331)`

---

# PR 6: the TUI

Branch `feat/f61-6-tui`. Needs PR 5 and, for the command list and snapshots, F62 PR 4.

### Task 15: the screens

**Files:** Create `cli:tui/screens/login.py`. Test: `tests/test_login_screens.py`.

**Interfaces, consumes:** Tasks 11 and 12. **Produces:**

- `ProviderListScreen(ModalScreen[tuple[str, str] | None])`, `__init__(self, *, active: tuple[str, str] | None = None, start: str | None = None, mode: Literal["login", "logout", "setup"] = "login")`. It returns the picked pair. It opens the other screens itself: `ProviderMenuScreen`, `KeyScreen`, `OllamaScreen`, `SignOutScreen`, and the custom form that is in `wizard.py:575` today, moved here.
- `ModelPickerModal` gets `models: list[str] | None = None` and loads a missing list in a worker. Today `on_mount` reads it on the UI loop.

Decisions:

- Layout and keys as in 7.1 to 7.3. Follow the existing modals: typography first, `carbon` theme colours, no boxes inside boxes.
- `provider_rows`, `blocked` and every save run in `asyncio.to_thread`. Checks run in an async worker that Esc cancels. A result for a screen that is closed is dropped.
- The key field is an `Input(password=True)`. It is cleared when the screen closes.
- Search filters on name and id, and keeps the groups.
- Sign-out needs a second Enter on the same button.

- [ ] **Step 1: Write the failing tests** with Textual's pilot

```python
def test_enter_enter_switches_to_a_connected_provider(): ...
def test_paste_check_save_then_models(): ...
def test_unreachable_saves_on_the_second_enter(): ...
def test_esc_during_the_check_saves_nothing(): ...
def test_esc_in_the_model_list_keeps_the_login(): ...
def test_ollama_small_window_and_loading_line(): ...   # Esc skips the loading
def test_plain_http_to_another_computer_shows_the_warning(): ...
def test_locked_passphrase_home_does_not_ask(): ...    # correction 11
def test_no_part_of_the_key_is_on_screen(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** - [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(tui): provider list and sign-in screens (#331)`

### Task 16: `/login`, `/logout`, `/settings`, first run

**Files:** Modify `cli:tui/app.py:569-583,2936-3045`, `cli:tui/screens/wizard.py`, `cli:commands/builtins.py:131`, and remove `cli:onboarding/validate.py` when nothing uses it. Test: `tests/test_onboarding_screens.py`, `tests/test_tui.py`, `tests/test_login_screens.py`, and the snapshot files.

Decisions:

- `/login`, `/connect` and `/logout` join `SAFE_WHILE_BUSY_COMMANDS`: the list opens during a turn. Changes to the chat go through `_defer_or_run` (`app.py:3719`). The login itself is saved at once.
- After a pick: `switch_model(model, provider, source="picker", approve=...)`, then `save_default_pair`. After a new key without a pick: `rebind()`. Today's `switch_model(active_model)` at `:2951` stores the pair with the chat, which a key change must not do.
- After a sign-in for the chat's own provider, the model list starts on the chat's model.
- `/settings`: `provider` and `key` become one row, "Providers (sign in, switch, sign out)".
- The wizard's provider and key sections become `ProviderListScreen(mode="setup")`. The rest still saves at the end, with the default pair (P7). The last four characters at `wizard.py:226` go away.

- [ ] **Step 1: Write the failing tests**

```python
def test_login_during_a_turn_waits_to_switch(): ...
def test_new_key_does_not_pin_the_chat(): ...
def test_sign_out_of_the_open_chat_keeps_the_typed_text(): ...
def test_first_run_login_survives_leaving(): ...   # next start: setup opens, the provider is listed as connected
def test_first_run_full(): ...                     # fake transport: list, key, model, theme, chat ready
def test_settings_has_one_provider_row(): ...
def test_connect_is_login(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. - [ ] **Step 3: Implement.** - [ ] **Step 4: Run** and `uv run mypy .`. Expected: PASS.
- [ ] **Step 5: On Linux or WSL,** add snapshots for the list (first run, and connected), the key screen, Ollama and sign-out, and update the changed ones (setup, settings, help). Look at each picture before you commit it.
- [ ] **Step 6: Commit** `feat(tui): /login, /logout and the provider list in setup (#331)`

---

# PR 7: the guide

Branch `docs/f61-7-guide`.

### Task 17: docs and the full run

**Files:** Rewrite `apps/docs/guides/providers.mdx`. Modify `apps/docs/quickstart.mdx:60-85`, `apps/docs/installation.mdx` (where it names keys), `packages/ziro-cli/README.md`, `core:skills/configuring-ziro-agents/models-and-mcp.md`, and the F61 entry in `docs/planning/roadmap.md`.

- [ ] **Step 1:** The guide: connect a provider, switch, sign out, each provider with its key page, Ollama with the context length, "Something else", which key is used, and two accounts through two homes. The dummy Ollama key goes away. vLLM and similar servers still need a placeholder key. Headless and CI use exported keys.
- [ ] **Step 2:** The downgrade row of section 10, in the accordion for an older version.
- [ ] **Step 3:** Run `tests/test_settings_skill.py` and the docs link check. Full test run: CI on the top of the stack, and the hermetic job started by hand (`workflow_dispatch`).
- [ ] **Step 4:** Go through "Done when" in #331, and write in the PR which test or check covers each point.
- [ ] **Step 5: Commit** `docs: connect a provider (#331)`

## Spec coverage

| Section | Tasks | Section | Tasks |
|---|---|---|---|
| 4.1, 4.2 | 1 | 7.5 | 14, 16 |
| 4.4, 4.5 | 2, 12 | 7.6 | 14 |
| 5 | 6, 7, 8 | 7.7 | 12, 13, 16 |
| 6 | 3, 4, 5 | 7.8 | 11, 13 |
| 7.1, 7.2 | 11, 15 | 7.9 | 3, 12 |
| 7.3 | 9, 11, 15 | 9 | 9, 10 |
| 7.4 | 14, 16 | 10, 11 | 2, 3, 7, 8, 11, 17 |
