# Secret store MVP (F57, pre-public slice): design

Status: written 2026-12-02 after the first implementation in
[#289](https://github.com/hRupanjan/ziro/pull/289); decisions D1 to D7 taken 2026-12-05 (section 6a),
and #289 updated to match. Section 6 keeps the options as they were put, for the record.
Issue: [#196](https://github.com/hRupanjan/ziro/issues/196) (F57). Related: F53
[#202](https://github.com/hRupanjan/ziro/issues/202) (the sandbox keeps agent commands away from
the keyring), F52 [#201](https://github.com/hRupanjan/ziro/issues/201) (`keyring` as an optional
extra).

## 1. Goal

Before the repository goes public, a user's provider API keys are no longer in a plaintext file and
no longer in the agent process's environment, where every child process inherits them.

### Requirements

1. Provider API keys saved through ziro are stored encrypted, per home, with the key outside the
   file.
2. ziro reads a key only where it builds a client, and never exports it to `os.environ`.
3. A real environment variable still wins, so CI, containers and `export` keep working.
4. A machine with no OS credential store still works.
5. The user can list, set, delete and migrate keys from the CLI without a value reaching argv or
   the terminal.
6. `ziro config doctor` shows a key still in plaintext and a store it cannot read.
7. Existing setups keep working with no action.

### Non-goals (left to the full F57, see section 7)

`--home`, passphrase and KMS key sources, the TUI modal and `/secrets`, per-server secret grants,
redaction, automatic migration, server and multi-tenant stores, `create_agent(secrets=...)`.

## 2. Storage

- **File.** `<home>/secrets.enc` holds `{"v": 1, "nonce": b64, "ct": b64}`. The plaintext is a JSON
  object of name to value, encrypted with AES-256-GCM (`cryptography`, now a direct dependency).
  Every write uses a fresh random 96-bit nonce.
- **Home id.** `<home>/ziro-home.json` holds `{"id": <32 hex>}`, written once and never changed. It is the
  GCM associated data, so a `secrets.enc` copied from another home does not decrypt even under the
  same key. It also names the keyring entry, so moving the home directory keeps its key.
- **Data key.** 32 random bytes, one per home, looked up in this order:
  1. `ZIRO_SECRETS_KEY`: urlsafe base64 of 32 bytes (`ziro secrets keygen` prints one).
  2. The OS keyring: service `ziro`, account `data-key:<home-id>`. Only a real credential store
     counts. The existing `plugins.user_config.keyring_available()` refuses `fail`, `null`,
     `keyrings.alt` and any backend with priority below 1.
  3. Neither available: `SecretStoreError`.
- **Writes.** `set` and `delete` hold the store's thread lock and then `file_lock(<path>)`, so other
  processes wait too. They re-read the file, change one entry and write atomically with mode 0600.
  `set` reads its own write back before returning, and `migrate` relies on that before it removes
  anything from `.env`.
- **Reads.** These are cached by the file's `(mtime_ns, size)`. While `secrets.enc` does not exist, a
  read touches neither the keyring nor `ziro-home.json`, so a user who never stores a key never gets a
  keyring prompt.
- **Errors.** Every failure is a `SecretStoreError` whose message names the file or the cause and
  never a value. This covers no key, a damaged keyring entry, a wrong key, a corrupt file and an
  unknown version.

## 3. Reading a key

`get_secret(name, store=None)` returns the process env value if one is set, otherwise the store's
value, otherwise `""`. An unreadable store logs a warning and reads as unset, and the doctor names
the cause. It is the only way core reads an API key. These sites now use it:

- `core.config.get_api_key`
- `core.config.provider_api_key`
- `state.env_store.resolve_api_key`
- the anthropic and openai connections and catalogs
- both reads in `llm/custom.py`
- voice STT and TTS
- the guardrails backend

The import-time `config.OPENROUTER_API_KEY` constant is gone.

Rule for new code (also in AGENTS.md): read a key through `get_secret`, never `os.getenv`, and never
copy a store value into `os.environ`.

## 4. Writing a key

`persist_env(updates)` routes every provider key (`provider_key_names`, section 6a, D1) to the store,
and removes it from `.env` and from `os.environ`. An empty value deletes it. This covers every
existing writer:

- the console and TUI wizards
- `/settings`
- `commit_custom_provider`

Other names go to `.env` as before. Passing an explicit `path=` writes the file only. `migrate`
uses that to strip keys after it has stored them.

## 5. CLI and doctor

- **`ziro secrets list`** prints names only.
- **`ziro secrets set NAME`** reads the value from a hidden prompt, or from stdin when stdin is not a
  terminal, never from argv.
- **`ziro secrets delete NAME`** removes one secret.
- **`ziro secrets migrate`** moves every `*_API_KEY` from `<home>/.env` into the store.
- **`ziro secrets keygen`** prints a new `ZIRO_SECRETS_KEY`.
- **Exit codes:** 0 for success, 1 when the store fails, 2 for a usage error.
- **`check_secrets` in the doctor** gives one warning per API key still in `<home>/.env`, and one
  error when `secrets.enc` exists but cannot be read.

## 6. Decisions as they were put (outcomes in 6a)

Each decision states what #289 does and the alternative.

- **D1. Which names are secrets.** #289 treats any name ending in `_API_KEY` as a secret. That covers
  the built-in providers, custom providers (`<LABEL>_API_KEY`) and the voice and guardrails key
  vars. The alternative is an explicit list, which is safer against a non-secret that happens to
  end in `_API_KEY` but has to be kept in step with custom providers. **Recommend keeping the
  suffix rule.**
- **D2. No credential store and no `ZIRO_SECRETS_KEY`.** #289 has `persist_env` fall back to writing
  the key into `.env` in plaintext, as before, with a log warning and a doctor warning. Plugin
  `userConfig` secrets refuse in the same situation ("never plaintext"). The alternative is to
  refuse: the wizard reports that there is no credential store and points at `ZIRO_SECRETS_KEY`.
  Refusing is stricter but blocks first-run setup on a headless box until the user sets the env
  key. **Recommend refusing, with the wizard explaining the `ZIRO_SECRETS_KEY` step.** Today's
  fallback writes new plaintext keys, which this feature exists to stop.
- **D3. Other credentials.** `LANGFUSE_SECRET_KEY`, `LANGFUSE_PUBLIC_KEY` and `DATABASE_URL` stay in
  `.env`, because the Langfuse SDK and SQLAlchemy read them from the env. The alternative is to
  store them and inject them at the one place each client is built. **Recommend deferring to the
  full F57.**
- **D4. Keys still in `.env`.** #289 leaves an existing `.env` key working: `load_env_layers` still
  loads it into `os.environ`. It moves only on `ziro secrets migrate` or the next wizard or
  `/settings` save, and the doctor warns until then. #196's acceptance criterion says "`os.environ`
  of the agent process holds no provider key after startup". That holds only after migration. The
  alternative is to migrate automatically at startup, with a backup and a read-back check. That is
  item 10 of #196, and it writes to the user's files on launch without asking. **Recommend
  deferring and leaving it explicit.**
- **D5. A trusted project's `.env`.** Keys in a project `.env` are still loaded into the env as
  before, and `migrate` does not touch them, because it only reads `<home>/.env`. **Recommend
  deferring.** #196 plans to offer a project's keys an import into a new home.
- **D6. `secrets.enc` and the fs deny list.** `read_file` can read `secrets.enc` and the home id file.
  Both are useless without the data key. The alternative is to add both to the `fs` deny list as
  defence in depth, a one-line change. **Recommend adding them.**
- **D7. Plugin `userConfig` secrets.** These stay in keyring service `ziro-plugins`, shared by every
  home, so two homes with the same plugin still overwrite each other's secret. **Recommend
  deferring.** This only matters once there are several homes, which needs `--home`.

## 6a. Decisions taken (2026-12-05) and the changes they make

- **D1, a secret is a provider API key.** `env_store.provider_key_names()` returns the key var of
  each built-in provider plus each custom provider in `custom_providers.json`. `persist_env`
  routing, `ziro secrets migrate` and the doctor warning all use this one rule.
  `is_secret_name` (the `*_API_KEY` suffix) is removed. A `BRAVE_API_KEY` that an MCP server
  inherits stays in `.env`.
- **D2, downgrade and tell the user.** With no store, a key is still written to `.env`. Every
  front-end then shows `env_store.plaintext_key_notice()`:
  - at session start, as a toast in the TUI and a yellow line in the REPL. This covers both setup
    wizards, which finish before the session starts;
  - after `/settings` saves a key, in either front-end.
  The notice names the keys and the file and gives the command to run. When a store is available,
  that is `ziro secrets migrate`. When it is not, it is "set `ZIRO_SECRETS_KEY` from
  `ziro secrets keygen`, then `ziro secrets migrate`". Headless `-p` runs show nothing;
  `config doctor` still warns.
- **D2, sources are pluggable.** `get_secret` reads, in order:
  1. the process env;
  2. each source named in `ZIRO_SECRET_STORES` (comma-separated; default `file`).
  - `file` is the built-in `EncryptedFileStore`.
  - Any other name is looked up in the `ziro.secret_stores` entry-point group. Its value is a
    factory `(home: Path) -> SecretStore`, so an AWS Secrets Manager, Vault or 1Password adapter
    ships as its own package and core takes no cloud SDK.
  - A source that raises is logged (exception type only) and skipped.
  - The doctor reports a name that does not resolve.
  - Writes (`ziro secrets set`, `persist_env`) always go to the file store.
  - Like `ZIRO_PLUGIN_DIRS`, `ZIRO_SECRET_STORES` names code to load. So only the real process env
    may set it, never a `.env` layer.
- **D3, defer.** How it would be done is in section 7a.
- **D4, D5, agreed.** `ziro secrets set` and `delete` also remove the name from `<home>/.env`, so an
  old plaintext copy (which counts as env and wins) cannot shadow the store.
- **D6, deny list.** `secrets.enc` and the home id file join `SENSITIVE_DENY_DEFAULTS`. The home id
  file is renamed from `home.json` to `ziro-home.json` before release: a bare `home.json` deny would
  block unrelated project files, and deleting this file loses the home's keys.
- **D7, plugin secrets are per home.** The keyring account becomes `<home-id>:<plugin_id>:<key>`,
  using the same home id as the data key.
  - **Reading an old entry.** An unnamespaced entry is still read, and copied to the new name, but
    only for an option that this home's `config.json` marker already lists. The marker is per home
    and gates every read, so a home that never set the option never reads another home's entry.
  - **Removing.** `unset` and plugin removal delete both names. Deleting the old name is exactly
    what happened before this change, so it is no regression.
- **Also: `ZIRO_SECRETS_KEY` never reaches a child.** User MCP servers and user hooks inherit the
  full environment, and they can read `secrets.enc`, so holding the key in `os.environ` would hand
  them every secret. `load_env_layers` moves it into process memory
  (`secrets.capture_env_key`), and only the real process env may set it.

## 7. Where this differs from #196

| #196 | This slice |
|---|---|
| `ziro/secrets/` package with `store.py`, `encrypted_file.py`, `key_sources.py`, `env_store.py`, `homes.py`, `redact.py`, `migrate.py` | One module, `ziro/secrets.py`; key sources are a fixed env-then-keyring order inside `EncryptedFileStore` |
| `KeySource` choice made by the front-end, `secrets: {backend, key_source}` setting | No setting; env key, then keyring |
| `create_agent(..., secrets=store)` | Not wired; `get_secret` takes an optional store, but no caller passes one yet |
| `--home`, homes index, own-home guard | Not done |
| Passphrase and KMS key sources | Not done |
| `SecretsModal`, `/secrets` | Not done; the wizard and `/settings` write through `persist_env` |
| Per-server and per-tool `secrets:` grants; user MCP servers on an allowlist env | Not done; user MCP servers lose provider keys only because keys are no longer in `os.environ` (section 6, D4). `ZIRO_SECRETS_KEY` is taken out of `os.environ` so no child inherits it |
| Plugin `userConfig` secrets namespaced by `<home-id>` | Done (section 6a, D7) |
| Redaction to `[secret:NAME]` | Not done |
| Automatic migration on first run | Explicit `ziro secrets migrate` (D4) |
| `EnvSecretStore`, cloud adapters through a `ziro.secret_stores` entry-point group, `DbSecretStore` | The entry-point group and `ZIRO_SECRET_STORES` are done (section 6a, D2); no adapter ships. The process env already wins in `get_secret`, which is what `EnvSecretStore` would do. No `DbSecretStore` |
| `.env` keys as a deprecated fallback, with a doctor warning | Same |

## 7a. D3: how Langfuse and database credentials would move (deferred)

Both have to be read where their client is built, then passed to it explicitly, as provider keys
now are. Nothing would be written back into `os.environ`.

- **Langfuse.** ziro reads `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` in
  `core/config.py`: at import (around line 149) and when the callback handler is built (around line
  963).
  - Both reads would use `get_secret`, and the handler and client would be built with
    `public_key=`, `secret_key=` and `host=` arguments.
  - The wizard's Langfuse section and `/settings` section 3 already write through `persist_env`, so
    adding the two key names to the routing rule moves them.
  - **Check first:** some Langfuse SDK versions also build their OpenTelemetry exporter from the env.
    We would need a test that the explicit arguments are the only ones used, with the env empty.
  - **Watch out:** evals and `tests/e2e` read Langfuse keys from the env to pull traces, so they
    would need the same fallback the provider keys got.
- **`DATABASE_URL`.** It is read in five places:
  - `core/config.py` lines 53 and 133 (`DATABASE_URL`, `USE_PRODUCTION`);
  - `state/threads_index.py`;
  - `capabilities/audit.py`;
  - `tools/shell_audit.py`.
  The value holds a database password, but its presence also switches ziro into production mode.
  So it would split in two:
  - a non-secret `ZIRO_DATABASE=postgres` flag (or the URL without its password) stays in `.env`
    and drives `USE_PRODUCTION`;
  - the password, or the whole URL, comes from `get_secret("DATABASE_URL")` at each of the five
    sites, through one `config.database_url()` helper that replaces the module constant.
  - **Note:** this deployment is exactly where an external source (`ZIRO_SECRET_STORES=aws`) is most
    likely, so D2's protocol already covers it once the reads go through `get_secret`.
- **Size.** About a day: a dozen read sites, two client constructors, a migration of the two names,
  and tests that none of the values reach `os.environ` or a child process.

## 8. Risks

- **Losing the data key loses the home's secrets.** This happens if a keyring entry is deleted or a
  `ZIRO_SECRETS_KEY` is lost. There is no export or rotate command yet. The keys are provider API
  keys, which the user can re-issue, so the loss is recoverable but annoying.
- **Same-user processes.** Any process running as the user can read the keyring entry, including
  a host-mode `run_shell` command. Encryption protects a copied file, not a live session. F53's
  sandbox is the boundary.
- **Stale cache.** Two processes writing within the filesystem's mtime granularity, with the same
  file size, could leave one process's cache stale until the next write. It is low impact: a key
  that was just replaced reads as the old one.

## 9. Testing

- **`tests/test_secret_store.py`** covers:
  - the round trip, with no plaintext name or value on disk;
  - no keyring access while the file is absent;
  - no credential store, then `ZIRO_SECRETS_KEY`;
  - a bad env key;
  - a wrong key;
  - a file copied from another home;
  - a corrupt file and an invalid name;
  - env over store, and an unreadable store reading as unset;
  - `persist_env` routing and the D2 fallback;
  - the CLI, including `migrate` and `keygen`;
  - the doctor check;
  - a damaged keyring entry and a short nonce.
- **Onboarding tests** assert that the key lands in the store.
