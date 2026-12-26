# Plugin secrets behind a host store (F57, stacked on #291): design

Status: plan written 2026-12-06, before implementation. Stacked on
[#291](https://github.com/hRupanjan/ziro/pull/291) (SDK secret store), which listed this as its
follow-up.

## 1. Goal

#291 left one keyring user in core: sensitive plugin `userConfig` options
(`ziro/plugins/user_config.py`). After this change core holds no keyring code at all. It keeps
the plugin option logic (schema, `config.json` markers, origin binding, masking), and it reads and
writes a sensitive value through a store the host installs. The CLI installs the keyring-backed
store, so CLI behaviour does not change.

## 2. Core API

In `ziro/secrets.py`:

```python
class PluginSecretStore(WritableSecretStore, Protocol):
    def available(self) -> bool: ...   # False: sensitive options can be neither saved nor read

def plugin_secret_store() -> PluginSecretStore | None
def set_plugin_secret_store(store: PluginSecretStore | None) -> None
```

- **Names** are `<plugin_id>:<key>`. Scoping them to a home is the store's job. The CLI prefixes
  the home id, as #289's D7 did.
- **No store installed** (the SDK default) behaves as "no OS credential store" did before: a set
  is refused with the same message, a read finds nothing, and an unset of a held option is refused.
  An SDK agent's plugins are off unless the host enables them, and a host that wants the CLI's
  keyring calls `ziro_cli.secrets_store.install()`.
- **Process-wide, not per agent.** Plugin options belong to the home, not to an agent, and the
  plugin registry is per process. So this is a process setting, unlike the API-key store.
- **`available()` is checked at call time**, as `keyring_available()` is today, so a keyring that
  goes away mid-session is noticed.

## 3. CLI (`ziro_cli/secrets_store.py`)

`KeyringPluginSecrets` gets the code that leaves core, unchanged:

- `keyring_available()`, which refuses plaintext and file backends;
- the `ziro-plugins` keyring service;
- the account `<home-id>:<name>`;
- the legacy `<name>` account: read and copied when the home's own entry is missing;
- `delete`, which removes both accounts.

`install()` also calls `set_plugin_secret_store(KeyringPluginSecrets())`. The `ziro plugin` prompt
asks `uc.secret_store_available()` instead of `uc.keyring_available()`.

## 4. What stays in core

The marker (`$sensitive_set`) stays the only thing that lets a secret be read. Peeking still never
touches the store. The rules are unchanged: a refusal is reported by exception type only, and
`forget_plugin` never raises.

## 5. Tests

- Existing plugin tests run as the CLI does. conftest installs `KeyringPluginSecrets` over the
  in-memory keyring. Imports of `KEYRING_SERVICE`, `_secret_name` and `keyring_available` move to
  `ziro_cli.secrets_store`.
- With no store installed, a sensitive set is refused, a read is empty, and nothing raises.
- A host's dict-backed `PluginSecretStore` receives `<plugin_id>:<key>` names, and set, read,
  unset and forget all go through it.
- The grep test in `tests/test_sdk_secret_store.py` tightens: no file in core imports `keyring`.
- `keyring` leaves the `ziro-core` dependencies. The CLI already declares it.

## 6. Risks

- **Data placement.** None. Values stay in the same keyring entries under the same accounts.
- **SDK hosts that relied on the keyring implicitly.** An SDK process with plugins enabled read the
  developer's keyring before; now it reads nothing until the host installs a store. That is the
  point of the change, and the README says so.
