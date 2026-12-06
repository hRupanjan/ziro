# Host-supplied secret store for the SDK (F57, stacked on #289): design

Status: plan written 2026-12-06, before implementation. Stacked on
[#289](https://github.com/hRupanjan/ziro/pull/289) (secret store MVP).
Issue: [#196](https://github.com/hRupanjan/ziro/issues/196) (F57, approach item 1).

## 1. Goal

Core knows which env names it needs (`OPENROUTER_API_KEY`, `<LABEL>_API_KEY`, ...) and how to ask
for their values. It does not know where values come from. The host passes a `secret_store`:

- **An SDK host** passes it to `create_agent(..., secret_store=...)`.
- **The ziro CLI** is a host like any other. It builds its own store (process env, then
  `ZIRO_SECRET_STORES` sources, then the encrypted file with its keyring key) and installs it as
  the process default.

### Requirements

1. Core contains only the `SecretStore` protocol, resolution through a store, and the plumbing that
   carries a store to every key read. It has no keyring, no `secrets.enc`, no entry-point source
   loading, and no `ZIRO_SECRETS_KEY`.
2. `create_agent(secret_store=...)` (and `AgentSpec.secret_store`) makes every key that agent reads
   come from that store. This covers its main model, model switches, the compaction summarizer,
   reflection, memory extraction, thread titles, guardrails, hook-prompt LLMs and subagents.
3. When a store is passed, core reads only that store. The process env is not consulted, so a
   process-wide `OPENROUTER_API_KEY` cannot override a tenant's key. A host that wants env first
   composes that into its store.
4. With no store passed, core uses the process default. That is `EnvSecretStore` (reads
   `os.environ`) unless the host replaced it with `set_default_secret_store`. A plain
   `create_agent()` therefore behaves as it did before F57, and never reads the developer's
   `~/.ziro/secrets.enc`.
5. Two agents in one process with different stores never see each other's keys. Caches keyed by
   agent (the subagent graph cache) include the store.
6. CLI behaviour is unchanged from #289.

### Non-goals

- Plugin `userConfig` secrets. They stay in core's `plugins/user_config.py` keyring code from #289.
  Moving them behind the store is a follow-up.
- Voice. It is CLI-only and reads through the process default.
- Model catalog fetches (`anthropic`/`openai`/custom model lists). They read the process default
  store and the cached list is shared; it holds model ids, not secrets, and a fetch with no key
  fails closed to the static list.

## 2. Core API (`ziro/secrets.py` after the change)

```python
class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...
    def names(self) -> list[str]: ...

class WritableSecretStore(SecretStore, Protocol):  # what persist_env writes through, if offered
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> bool: ...

class SecretStoreError(Exception): ...

class EnvSecretStore:      # os.environ, read at call time; the default
class ChainSecretStore:    # first store with a value wins; a store that raises is logged by type and skipped

def default_secret_store() -> SecretStore
def set_default_secret_store(store: SecretStore) -> None
def get_secret(name: str, store: SecretStore | None = None) -> str   # store, else the default; "" when unset
```

- **Writes.** `persist_env` sends a provider key (`env_store.provider_key_names()`) to the default
  store when that store is a `WritableSecretStore`; otherwise it writes `.env`, as before F57. A
  `SecretStoreError` from the store also falls back to `.env`. That is #289's D2 downgrade, and
  the CLI's notice still covers it.
- **`ZIRO_SECRETS_KEY` and `ZIRO_SECRET_STORES`.** They stay in core's list of names a `.env` layer
  may not set, because that list is about env loading, which core owns. Moving the key out of
  `os.environ` (`capture_env_key`) becomes a CLI step.

## 3. CLI host (`ziro_cli/secrets_store.py`, new)

The following move here from core, unchanged:

- `EncryptedFileStore`
- the keyring key source and `ZIRO_SECRETS_KEY` handling, including `capture_env_key` and
  `store_available`
- `ZIRO_SECRET_STORES` with `ziro.secret_stores` entry-point loading

`home_id` stays in core: core owns `ZIRO_HOME`, and plugin secrets (D7) use it.

`cli_secret_store()` returns `ChainSecretStore([EnvSecretStore(), *configured sources])`. Its
`set`/`delete` go to the home's `EncryptedFileStore`. `install()` calls `capture_env_key()` and
`set_default_secret_store(cli_secret_store())`, and runs first in `ziro_cli.main.main()`. Every
subcommand routes through there.

The following also move to the CLI, because they talk about the file store and its commands:

- `check_secrets`, registered as a doctor `extra_check` the way themes are;
- `plaintext_key_notice`;
- the `ziro secrets` command, which imports from the new module.

## 4. Plumbing (explicit, no contextvar)

A contextvar would not reach ziro's hook thread pools (`hooks/runner.py` `_CC_POOL`/`_ASYNC_POOL`,
and the raw thread in `hooks/cc.py`), and the hook-prompt LLM is built there. So the store is
passed explicitly to these choke points:

1. **Resolvers.** `ConnectionResolver.resolve(store: SecretStore | None = None)` in all four
   resolvers, and `build_adapter(..., secret_store=)`.
2. **LLM builders.** `get_llm`, `get_agent_llm`, `get_summary_llm`, `get_reflection_llm` in
   `core/config.py`, and `_extraction_llm` in `graph/graph.py`, take `secret_store=` and pass it on.
   `raise_max_tokens_adapter` reuses the store the adapter was built with, recorded on
   `AdapterBuild`.
3. **`build_graph(..., secret_store=)`.** It passes the store to the compaction, reflection and
   extraction builders and to `GuardrailEvaluator.from_policies` → `make_backend(cfg, store)`. It
   sets `HookRunner.secret_store`, which hands it to prompt hooks in `runtime["secret_store"]` for
   `hooks/cc.py::_prompt_llm`. It never enters `configurable`, which is serialized.
4. **`TurnRunner(secret_store=)`.** It is fed from `AgentSpec.secret_store` by `Agent`, and used in
   `_build_llm`, `_rebuild_graph` (`SpawnContext`, `build_graph`) and `maybe_title_thread`. Every
   switch and rebuild goes through these. The store lives on the runner, not the profile, because
   `switch_agent` replaces the profile.
5. **Subagents.** `SpawnContext.secret_store` reaches `get_child_graph` and the child's `get_llm`.
   The store's `id()` joins the `_GRAPH_CACHE` key. The route checks
   (`routes.credentialed_instances(store)`, `provider_api_key(p, store)`) take it too.
6. **Host jobs.** `HostJobBinding.secret_store` carries the agent's store to the queue worker's
   `SpawnContext` and `build_graph`.

A `None` store anywhere means "the process default", so every CLI call path keeps working without
change.

## 5. Tests

- **Tenant isolation.** Two `create_agent` instances in one process, each with its own dict store,
  build with their own keys. The env var for the same name is set and ignored by both. Their
  subagents inherit the parent's key, and the graph cache does not mix them.
- **Every listed builder** (summary, reflection, extraction, title, guardrails, hook prompt) reads
  the passed store. Each is checked by stubbing `build_adapter` or the resolver and recording the
  store it received.
- **Default store.** A plain `create_agent()` reads env only and never touches `secrets.enc` or
  the keyring, even when the home has both.
- **CLI.** After `install()`, behaviour matches #289: the existing `test_secret_store.py` passes
  with imports moved to `ziro_cli.secrets_store`.
- **Persist routing.** `persist_env` writes a key through a writable default store, writes `.env`
  with the env default, and falls back to `.env` on `SecretStoreError`.
- **Core has no file store left.** `ziro.secrets` and the rest of `ziro-core` must not import
  `keyring` for secrets, `cryptography`, or `importlib.metadata.entry_points`. A grep test
  enforces it.

## 6. Risks

- **A missed read site.** A key read that still calls `get_secret(name)` with no store silently
  uses the process default. For an SDK tenant, that is env only, not another tenant's store: it
  fails closed, not open. The isolation test covers the listed builders, and a grep test lists
  every `get_secret(` call in core so a new one must be reviewed.
- **Signature churn.** `resolve()` gains a parameter, and third-party `ConnectionResolver`
  implementations break. There are none outside the repo today, and the parameter has a default.
- **`cryptography` dependency.** It moves from `ziro-core` to the `ziro` CLI package. Core still
  gets it transitively through `keyring` and `mcp[crypto]`.
