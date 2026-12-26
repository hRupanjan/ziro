# F57 completion (stacked on #292): design

Status: plan written 2026-12-09, before implementation. These are the items from
[#196](https://github.com/hRupanjan/ziro/issues/196) that #289, #291 and #292 left open. They are
built in this order, one commit each, so a partial stack is still coherent.

## 1. Redaction (issue item 9)

- **Core `ziro/redact.py`.** `Redactor(store)` replaces every known secret value with `[secret:NAME]`.
  - Known values are the provider keys plus `store.names()`, read through the store.
  - Values shorter than 8 characters are skipped, because they would match ordinary text.
  - Common key shapes (`sk-...`, `ghp_...`, `github_pat_...`, `AKIA...`, `xox?-...`, `AIza...`) become
    `[secret:redacted]`.
  - Values are cached for 5 s, so a tool result never pays a decrypt.
- **Applied at:**
  - the point where a tool result's `ToolMessage` is created (`make_dynamic_tool_node`), for both
    the model and the transcript;
  - the CLI's loguru sinks, through a patcher;
  - the Langfuse client, through `mask=`.

## 2. Child processes get secrets only by explicit grant (item 8)

- **User stdio MCP servers.** They move from the full environment to `allowed_env()`, plus the
  values named in the server config's `secrets: [NAME]` (read from the store), plus the server's own
  `env`. This matches what plugin servers already get.
- **`run_shell`.** Gets granted names from the agent's shell policy, `secrets: [NAME]`, and shows
  `secrets: NAME, ...` in the approval prompt.

## 3. `--home` and the homes index (items 4, 5)

- **`ziro --home NAME|PATH`.** A bare name means `~/.ziro-NAME`. It sets `ZIRO_HOME` before anything
  else reads it.
- **The index.** `install()` records the home's name, path and id, never values, in
  `<user state dir>/ziro/homes.json`.
- **`ziro homes`.** Lists the index with the secret names each home has.

## 4. Key sources (item 3)

- **Selection.** `ZIRO_SECRETS_KEY_SOURCE` = `keyring` (default) | `passphrase` | `env` | the name
  of a `ziro.key_sources` entry point (KMS or Vault adapters).
- **Passphrase.** scrypt over a per-home salt kept in `ziro-home.json`. Asked once per process
  with a hidden prompt, or read from `ZIRO_SECRETS_PASSPHRASE` for scripts.

## 5. Migration offer (item 10)

- **Interactive offer.** At an interactive launch, when the home's `.env` holds provider keys and a
  store is usable, ziro asks once to move them.
- **Backup.** `migrate` writes `.env.bak` before stripping the keys.
- **Declined.** The answer is remembered, and the existing notice and doctor warning remain.

## 6. `/secrets` (item 6)

- **Slash command** (TUI and REPL). `/secrets` lists names with their set/unset state, never values.
  `/secrets delete NAME` removes one.
- **Setting a value.** `/secrets set NAME` reads the value from hidden input in the REPL and from a
  password-masked modal in the TUI.

## Not in scope

`DbSecretStore`, and bundled cloud adapters beyond the entry-point hooks.
