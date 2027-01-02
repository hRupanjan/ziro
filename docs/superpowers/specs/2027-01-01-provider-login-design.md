# Provider login (F61): design

Status: written and approved 2027-01-01. Nothing is built yet.
Issue: [#331](https://github.com/hRupanjan/ziro/issues/331) (F61). Builds on F57
[#196](https://github.com/hRupanjan/ziro/issues/196) (secret store, shipped). Related:
[#242](https://github.com/hRupanjan/ziro/issues/242) (owner decisions).

**This spec reverses #242, item 1.** Until now an exported key won over a stored key. From F61 on, a
login stored in ziro wins (section 5).

## 1. Goal

A user picks a provider from a list, signs in, picks a model and starts. They never type an address
or an API style for a provider ziro knows, and never type a key for a provider that needs none.

### Requirements

1. One list of providers opens from first-run setup, from `/login` in a chat, from `/settings`, and
   from `ziro login` in a terminal.
2. The list has OpenRouter, Anthropic, OpenAI, DeepSeek, OpenCode Zen, OpenCode Go, Ollama and
   "Something else".
3. Adding a provider that speaks the OpenAI or Anthropic format takes one catalog entry, and no new
   screen.
4. A sign-in is tested with a free request before it is saved. A failure says what to fix.
5. Ollama works without a key, for the main chat and for subagents.
6. Provider and model stay one pair, also when a gateway serves a `claude-*` or `gpt-*` model.
7. Keys go to the encrypted store when it works, per home. Never into logs, a model's context or a
   command line.
8. An untrusted project cannot choose or change a provider, an address or a credential.
9. Existing keys and `custom_providers.json` keep working.
10. Everything works over SSH and without a browser.

### Non-goals

- Several accounts for one provider in one home. A second account is a second home
  (`ziro --home work`).
- Switching providers by itself when one hits a limit.
- Ollama Cloud, and a keyless choice in the "Something else" form (section 10).
- Downloading the catalog.
- Browser sign-in in the first version. Section 8 designs it so the first version does not block it.

## 2. Approaches

| | Approach | For | Against |
|---|---|---|---|
| **A** | **A catalog inside ziro. Connecting writes a small entry to `custom_providers.json`.** | Storage, routing, subagents and file protection already work with that file. A new provider is one entry. | A new provider needs a ziro release |
| B | One code folder per provider, like the three built-in ones | Full control per provider | Each one repeats the same code |
| C | Download the catalog, as OpenCode does with its model list | New providers without a release | A remote file would decide where keys are sent |

**Picked: A** (the user, 2027-01-01).

## 3. Decisions

Taken by the user on 2027-01-01:

- **D1.** Approach A.
- **D2.** The commands are `/login` and `/logout`, and `ziro login` and `ziro logout`. `/connect` is a
  second name for `/login`.
- **D3.** Keys and Ollama first. Then browser sign-in for OpenRouter, then for OpenCode once OpenCode
  confirms that ziro may use its own app name. ChatGPT sign-in is a separate roadmap item.
- **D4.** An exported key does not connect a new provider by itself. `/login` offers to use it.
  OpenRouter, Anthropic and OpenAI still work from an exported key alone.
- **D5.** One account per provider per home. A new home starts with no stored logins. Two homes can
  run at the same time.
- **D6.** A login stored in ziro wins over an exported key. The exported key is used when this home
  has no stored login.

- **D7.** Signing out in the middle of a chat does not move the chat. It keeps its provider and model,
  and goes on with them after the next sign-in (section 7.7).
- **D8.** The provider list shows which logins are connected and which one is in use (section 7.1).

Proposals, all agreed by the user on 2027-01-01:

- **P1.** D6 covers provider keys only. Other secrets keep their order.
- **P2.** A one-time notice tells users who have both a stored and a different exported key which one
  is now used.
- **P3.** A key always goes to the encrypted store when the machine has a credential store: Windows
  Credential Manager, macOS Keychain or a Linux keyring. Only a machine with none, such as a small Linux
  server, saves it in the home's `.env` with a warning, as decided in F57. That key then counts as a
  stored login. Otherwise signing in would have no effect there.
- **P4.** Signing out of Zen or Go signs out of both, because they share one key.
- **P5.** DeepSeek, Zen and Go use the Anthropic style (section 4.2 says why).
- **P6.** Picking a model after `/login` in a chat sets the default for new chats and also fixes that
  chat to it, like `/model` does. Otherwise a chat that once used `/model` would go back to its old
  provider after a restart.
- **P7.** In first-run setup, a login is saved as soon as its check passes, even if the user then
  leaves. The default provider and model are still saved only at the end.

## 4. Catalog

### 4.1 Format

A tuple of frozen dataclasses in a new core module, `ziro/llm/catalog.py`. It is Python and not JSON,
so `mypy` checks it and no parser is needed. It lives in core because core decides whether a provider
needs a key. It imports neither config nor an SDK.

```python
@dataclass(frozen=True)
class CatalogEntry:
    id: str                       # also the label in custom_providers.json
    name: str                     # shown in the list
    group: Literal["popular", "local"]
    note: str                     # one short line beside the name
    sign_in: Literal["key", "none"]   # "browser" joins in section 8
    style: Literal["openai", "anthropic"]
    base_url: str
    key_env: str = ""             # empty when sign_in is "none"
    key_url: str = ""             # the page where a user makes a key
    check: str = ""               # the free request that tests the sign-in
    models: Literal["openai", "anthropic", "deepseek", "opencode", "ollama"] = "openai"  # list shape
    models_url: str = ""
    suggested_model: str = ""     # empty: the user must pick
    ask_address: bool = False     # only Ollama
    builtin: bool = False         # the three native providers: never written to the file
```

OpenRouter, Anthropic and OpenAI are entries with `builtin=True`. Their adapters do not change. The
check addresses in `onboarding/validate.py` move into the catalog, so there is one list.

### 4.2 First entries

| id | Style and address | Key name | Key page | Check |
|---|---|---|---|---|
| `openrouter` | native adapter | `OPENROUTER_API_KEY` | `https://openrouter.ai/keys` | `GET https://openrouter.ai/api/v1/key` |
| `anthropic` | native adapter | `ANTHROPIC_API_KEY` | `https://platform.claude.com/keys/api-keys` | `GET https://api.anthropic.com/v1/models` |
| `openai` | native adapter | `OPENAI_API_KEY` | `https://platform.openai.com/api-keys` | `GET https://api.openai.com/v1/models` |
| `deepseek` | anthropic, `https://api.deepseek.com/anthropic` | `DEEPSEEK_API_KEY` | `https://platform.deepseek.com/api_keys` | `GET https://api.deepseek.com/user/balance` |
| `opencode-zen` | anthropic, `https://opencode.ai/inference/anthropic` | `OPENCODE_API_KEY` | `https://opencode.ai/console` | `GET https://opencode.ai/inference/v1/models` |
| `opencode-go` | anthropic, `https://opencode.ai/inference/go/anthropic` | `OPENCODE_API_KEY` | `https://opencode.ai/console` | `GET https://opencode.ai/inference/go/v1/models` |
| `ollama` | openai, `http://127.0.0.1:11434/v1` | none | none | `GET /api/tags` on the server's root |

Model lists: DeepSeek `https://api.deepseek.com/models`. Zen and Go use their check address. Ollama
uses `/api/tags`. The native three keep the lists they have. Only DeepSeek has a suggested model,
`deepseek-flash`, the cheaper of its two. For Zen, Go and Ollama the user must pick, because the choice
decides what they pay or what they have installed.

**Why the Anthropic style for DeepSeek.** DeepSeek thinks by default. In the OpenAI style, every
request with tools must send the earlier `reasoning_content` back, or the API answers 400
([source](https://api-docs.deepseek.com/guides/thinking_mode), read 2027-01-01). ziro's OpenAI adapter
has no code that sends it back. In the Anthropic style the thinking text is part of the message
content, which ziro keeps. Zen and Go serve DeepSeek and similar models, and translate every API style
for every paid model, so they use the same style. Before its PR merges, each of the three needs one
real chat with tools and thinking. That costs a little, so it is asked for first.

### 4.3 Where provider facts come from

All read on 2027-01-01. A made-up key got 401 from each hosted check address. No real key was tested,
and Ollama was not tested live.

| Provider | Fact | Source |
|---|---|---|
| OpenRouter | Keys, and a browser sign-in (PKCE) for other apps that returns a normal key | [OAuth guide](https://openrouter.ai/docs/guides/overview/auth/oauth.md) |
| Anthropic | Other apps may not offer Claude.ai login or use plan credentials. Key only | [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance.md) |
| OpenAI | A key. ChatGPT plan sign-in is a preview for open-source and personal local apps, and works only with the Responses API. ziro uses Chat Completions | [Token sharing](https://developers.openai.com/siwc/token-sharing-open-source.md) |
| DeepSeek | Both styles, 1M context, 384K output. 401 is a wrong key, 402 is no balance. `/user/balance` has `is_available` | [API docs](https://api-docs.deepseek.com/), [pricing](https://api-docs.deepseek.com/quick_start/pricing) |
| DeepSeek | Browser sign-in for other apps: **not documented** in the pages read | same |
| Ollama | The local API needs no key. Default context is 4k tokens under 24 GiB of video memory, 32k up to 48, 256k above. Agents need at least 64000 | [Authentication](https://docs.ollama.com/api/authentication.md), [context length](https://docs.ollama.com/context-length.md) |
| Ollama | `/api/ps` gives the context length of a running model | [API reference](https://docs.ollama.com/api/ps.md) |
| OpenCode | Other agents are supported with a Console key. Every API style serves every paid and Go text model | [Harnesses](https://opencode.ai/docs/console/harnesses/) |
| OpenCode | Free chat models answer 403 outside OpenCode, even with a key | [Inference API](https://opencode.ai/docs/console/api/inference) |
| OpenCode | Go requires a stable `x-opencode-session` | [Go](https://opencode.ai/docs/console/go) |
| OpenCode | Browser sign-in works in OpenClaw with its own app name ([PR](https://github.com/openclaw/openclaw/pull/202949)). A rule for registering other apps: **not documented** in the pages read | same |
| OpenCode | What `/inference/go/v1/usage` answers for a key without Go: **not documented** in the pages read | same |

Ideas come from OpenCode's source (MIT, commit `1ef0f637`, 2027-01-01): the list with a "popular"
group, asking Ollama for model details, and the refresh rules in section 8. No code is copied.

### 4.4 The entry a sign-in writes

```json
{
  "deepseek": {
    "catalog": "deepseek",
    "style": "anthropic",
    "base_url": "https://api.deepseek.com/anthropic",
    "headers": {},
    "models": ["deepseek-flash", "deepseek-v4-pro"]
  }
}
```

- `catalog` is a new field. It links the entry to its catalog row, which gives the key name, the sign-in
  method and the way to list models.
- `context_length` is the other new field, for Ollama only (section 7.3).
- `models` starts with the model the user picked. For Zen, Go and Ollama it holds just that one.
- The other fields are written in full, so an older ziro can read the file and never falls back to
  another address.
- **The file decides the address.** If a provider moves, the user signs in again. `ziro config doctor`
  says when the file and the catalog differ.
- An entry without `catalog` is the user's own, and works exactly as today.
- An unknown `catalog` value is treated as the user's own entry.
- The three native providers are never written to the file. Being signed in means having a key, as
  today.

Writes become atomic and hold `file_lock`. If the file is not valid JSON, `/login` refuses and names
the file. Today a save over a broken file would replace every entry in it.

### 4.5 Name clashes

- **The user already has an entry with the same label.** Theirs stays. The list shows it as "your own
  entry", and `/login` on that row only offers a new key for it. To use the catalog row, they first
  rename or remove their entry.
- **Another entry uses the same key name.** For example, a user's own `OpenCode` label already reads
  `OPENCODE_API_KEY`. If both addresses have the same host, the key is shared. If the hosts differ,
  `/login` refuses and names the other entry. So a key never goes to a second host.

## 5. Which credential is used

Order for a provider key in the ziro CLI:

1. The login stored in this home: each source in `ZIRO_SECRET_STORES`, in order.
2. This home's `.env`, where ziro puts a key when no credential store works (P3).
3. The process environment: an exported key, or one from a trusted project's `.env`.

The change is in `CliSecretStore.get`, and applies to the names in `provider_key_names()`. Every other
name keeps its order, environment first. An SDK host is not affected: a store it passes is still the
only source, and its default is still the environment.

**Knowing where a key comes from.** `load_env_layers` copies every `.env` into `os.environ`, so today
ziro cannot tell an exported key from one in a file. It must record the source of each provider key
name while it loads. The order above, the list, the notice, the sign-out texts and the doctor all use
that record.

**Writing a key.** Sign-in and sign-out get their own write path, because `persist_env` does two things
that do not fit:

- It removes the name from `os.environ`, so an exported key would be gone when the user signs out in the
  same session. The new path leaves an exported value alone. It removes a value only if it came from the
  home's `.env`.
- It falls back to `.env` after any store error, and tells nobody. The new path uses `.env` only when the
  machine has no credential store. If the store exists but is locked or damaged, sign-in stops with that
  error and writes nothing.

**When a saved login would not be used**, sign-in stops before it asks for a key:

- `ZIRO_SECRET_STORES` does not list `file`: "Ziro is set to read keys from `<sources>` only. Add `file` to
  `ZIRO_SECRET_STORES`, or put the key there."
- An earlier source already has this key: "`<source>` already gives ziro this key. Change it there."

What follows from this:

- CI, containers and servers with no stored login keep working from exported keys.
- `OPENROUTER_API_KEY=... ziro` no longer overrides a stored login. Use another home for that.
- A key in a trusted project's `.env` no longer overrides the user's own login.
- **Redaction must cover both keys.** Today it redacts the winning value only. The losing exported key
  is still in the environment and could be printed by a command, so it is redacted too.

**The one-time notice (P2).** When a home has a stored key and a different exported key for the same
provider, the TUI and the REPL show this once per home and provider:

> OpenRouter: ziro now uses the login stored in this home, not the exported `OPENROUTER_API_KEY`. To
> use the exported key, run `ziro logout openrouter`.

Until PR 5 adds that command, the text names `ziro secrets delete OPENROUTER_API_KEY`.

It compares the values in memory and prints neither. What was shown is remembered in the UI
preferences file by provider name. Headless runs stay silent. `ziro config doctor` always lists the
case.

## 6. When a provider is ready

One function in core, `provider_ready(label, store)`, replaces the tests for "has a key":

| Provider | Ready when |
|---|---|
| The three native ones | They have a key from any source in section 5 |
| A catalog entry with a key | It is in this home's file and has a key |
| A catalog entry with `sign_in: none` | It is in this home's file |
| The user's own entry | It is in this home's file and has a key, as today |

So an exported `DEEPSEEK_API_KEY` alone changes nothing (D4), and Ollama is ready only for users who
connected it. Callers that switch to it: `credentialed_instances`, `missing_provider_key`,
`api_key_present` and the wizard's gate.

- **No key is ever sent for Ollama.** The client library needs some value, so the connection gives it
  the fixed text `no-key`. It must never be empty, so that the library cannot pick up
  `OPENAI_API_KEY` from the environment and send it to that address.
- **`provider_env(label)`** returns the catalog's key name for a linked entry. The model variables keep
  their derived names, such as `OPENCODE_GO_MODEL`.
- **The default provider.** `ZIRO_LLM_PROVIDER` decides, as today. If it is not set: the first native
  provider with a key, then the first ready entry in the file.
- **The default model.** A provider with no model set uses the first model in its entry. Today it would
  get OpenRouter's default model name.

### Keeping provider and model together

`provider_of_model` guesses the provider from the model name. That is wrong for a gateway: `claude-*`
on Zen is guessed as Anthropic. This was seen in the code, not run. Four rules fix it:

1. **A model chosen in a chat belongs to the provider in use**, when that provider is not one of the
   three native ones. `switch_model` passes the provider along with the model. Between the native three,
   the guess still works as today.
2. **An agent that names both keeps both.** `compatible_model` does not drop a model whose agent names
   the same provider.
3. **A tier is not guessed.** `${EXECUTION_MODEL}` is already resolved for the active provider, so the
   result is used as it is.
4. **The chat's own pair is not guessed again.** Summaries and memory reflection receive the active
   provider and model, and today pass them through `compatible_model`. On a gateway that would replace the
   model in silence. They use the pair as it is, and check only a `summary_model` or `reflect_model` from
   the settings.

`compatible_model(pinned, provider)` cannot tell these cases apart, so it gets a third argument: the
provider the model was named with, if any. The places are:

- core: `TurnRunner._resolve_provider_model` and `switch_model`, `get_agent_llm`, `get_summary_llm`,
  `get_reflection_llm`, and `_extraction_llm` in `graph/graph.py`;
- the REPL's `commands/session.py`: the agent switch, the chat switch, and the function behind `/model`,
  which takes no provider today.

Chats already store both values, so old chats keep their pair.

## 7. Screens

### 7.1 The provider list

First-run setup opens with this list. `/login`, `/connect` and the provider row in `/settings` open
the same one.

```text
 Connect a provider                     home: work     type to search
 ────────────────────────────────────────────────────────────────────
 Connected
   DeepSeek         signed in                       ● this chat
   OpenRouter       using OPENROUTER_API_KEY        default for new chats
   Ollama           connected, no key
   my-corp          signed in, your own entry
 Popular
   Anthropic        Claude models
   OpenAI           GPT models
   OpenCode Zen     many models, pay as you go
   OpenCode Go      many models, monthly plan
 Other
   Something else   any OpenAI or Anthropic style address
 ────────────────────────────────────────────────────────────────────
 Enter opens · Esc closes
```

- **Connected providers come first**, in their own group. The rest keep their groups: "Popular", "On this
  computer" and "Other". In a first run with nothing connected, the "Connected" group is not shown.
- **How it is connected:** `signed in`, `using <NAME>` (an exported key), `connected, no key`, or
  `sign in again` (the provider refused the saved login in this session).
- **What is in use:** `this chat` marks the provider of the open chat, and `default for new chats` the
  default. One provider can have both.
- **Which account:** there is one login per provider per home, so the title names the home. Ziro does not
  show an account name or a part of the key. A key does not always say whose it is.
- The list makes no network calls. `ziro login` prints the same groups and marks, without `this chat`.

Enter on a provider that is not connected starts the sign-in. On a connected one it opens a short menu:

```text
 DeepSeek   ✓ signed in
   Use it          pick a model
   New key
   Sign out
```

"Use it" is selected first, so switching provider is Enter, Enter and a model. Ollama has "Change the
address" in place of "New key". For a native provider on an exported key, "New key" reads "Sign in with a
key", and "Sign out" is not shown.

### 7.2 Signing in with a key

```text
 DeepSeek
 1. Make a key:  https://platform.deepseek.com/api_keys      o opens it
 2. Paste it here:  ••••••••••••••••••••
 Enter checks and saves · Esc goes back
```

- The address is always shown in full, so it can be opened on another machine.
- If the key's variable is exported and nothing is stored, the screen first offers "Use the exported
  `DEEPSEEK_API_KEY`". Ziro then connects the provider and does not copy the key.
- If the same key is already stored, for example for Zen when connecting Go, it offers "Use the saved
  key".
- For Go, one line says that the key must come from a workspace with Go, and that the check cannot tell.

### 7.3 Ollama

1. Ask for the address, filled with `http://127.0.0.1:11434`. A trailing `/v1` or `/api` is removed.
   The address must be `http` or `https`, with no user name or password in it.
2. Read the installed models with `/api/tags`, and `/api/show` for each (four at a time). Keep the ones
   that can chat. Mark the ones without tool support, and put them last.
3. After the user picks a model, read `/api/ps` for its real context length. If the model is not
   running, ask Ollama to load it, with a visible "Loading" line that Esc skips. That a request with no
   prompt loads a model is to be confirmed in its PR.
4. Under 64000 tokens, show this and let the user go on:

> Ollama gives this model 4096 tokens. Ziro needs about 64000 to work well. In the Ollama app, raise
> the context length in Settings. Or start Ollama with `OLLAMA_CONTEXT_LENGTH=64000 ollama serve`.

The length found is saved in the entry as `context_length`. Compaction reads it each time the graph is
built, in this order:

1. what `/api/ps` says, when the model is running;
2. the saved length;
3. 32768, when neither is known.

The result is never more than the model's own maximum. Guessing too low only summarises early. Guessing
too high would lose the start of a chat in silence.

### 7.4 Picking a model

The same filter list as today. Picking a model saves this provider and model as the default. In a chat,
it also switches that chat and stores the pair with it (P6), through `switch_model` with its new provider
argument. `switch_provider` stores nothing with the chat, and keeps doing so for its other callers. The
switch waits for a running turn to end, as `/settings` does now. Esc keeps the provider connected and
changes nothing else.

After the model, first-run setup goes on with theme and the advanced section as today.

### 7.5 `/settings`

The "provider" and "key" rows become one row that opens the provider list. The other rows stay. The
REPL's `/settings`, which asks only for an OpenRouter key today, calls the same sign-in steps.

### 7.6 Terminal

```text
ziro login                     the numbered list, then the same steps
ziro login deepseek            straight to one provider
ziro login deepseek --model deepseek-flash < key.txt
ziro login ollama --address http://192.168.1.5:11434 --model qwen3
ziro logout deepseek
```

- A key comes from a hidden prompt, or from standard input when that is not a terminal. There is no
  `--key` option, and a key typed as an extra argument is refused without repeating it.
- Without a terminal, `--model` is needed unless the catalog suggests one. `--use-exported` connects
  with the exported key.
- Exit codes: 0 done, 1 the sign-in failed or could not be saved, 2 wrong usage.
- `ziro --home work login` signs in to another home.
- The REPL runs the same steps through `session.repl_input`, never through `getpass`.

### 7.7 Signing out

`/logout` lists the connected providers, and `ziro logout` does the same. In the TUI, a second press
confirms. It deletes the stored key from the file store and from the home's `.env`, and removes the
catalog entry from the file. The user's own entry stays, without its key.

| Case | What the user reads |
|---|---|
| Normal | "Signed out of DeepSeek." |
| A native provider with an exported key | "Signed out of OpenRouter. Ziro now uses the exported `OPENROUTER_API_KEY`." |
| Zen or Go (P4) | "OpenCode Zen and OpenCode Go share this key. Both will be signed out." Any other entry with the same key name is listed too |
| The key comes from another source, such as a cloud vault | "This key comes from `<source>`. Remove it there." |
| It was the provider of this chat | "Signed out of DeepSeek. This chat waits. Run `/login deepseek` to go on, or pick another model with `/model`." |

**The chat stays where it is (D7).** A running turn finishes first. Then:

- Signing out stores the chat's provider and model with the chat, if they were not stored yet.
- A message sent before the next sign-in is not sent to any provider. The chat shows: "This chat uses
  DeepSeek, which is not connected. Run `/login deepseek`, or pick another model with `/model`." The typed
  text is kept. Older chats show the same when they are opened.
- After `/login deepseek`, the model list starts on the chat's own model. Enter or Esc keeps it, and the
  chat goes on with its full history.
- Ziro uses the login that was just entered. If the user enters a key of another account, the chat goes
  on with that account. Ziro cannot always tell the difference.
- A chat is never moved to another provider in silence. The one exception to waiting is a native provider
  with an exported key: it goes on with that key, and the sign-out message says so.

If the default provider is signed out, `ZIRO_LLM_PROVIDER` is cleared, and new chats use the next ready
provider. With none left, a new chat opens the provider list.

Signing out does not cancel the key at the provider. The message for a key adds: "To cancel the key
itself, delete it on the provider's page."

### 7.8 Results of a check

One free request, 8 seconds at most, and no redirects are followed. Today every HTTP error counts as a
wrong key. New:

| Answer | What the user reads | Saved |
|---|---|---|
| 2xx | nothing | yes |
| 401, 403 | "DeepSeek refused this key. Copy it again from `<key page>`." | no |
| 2xx, but DeepSeek's `is_available` is false | "The key works, but the account has no balance. Top up at `https://platform.deepseek.com/top_up`." | yes |
| 429, 5xx | "DeepSeek has a problem right now (503). Enter again saves the key without a check." | second time |
| Cannot connect | "Could not reach DeepSeek. Check your connection. Enter again saves the key without a check." | second time |
| Ollama does not answer | "Nothing answers at `http://127.0.0.1:11434`. Start Ollama, or change the address." | no |
| Ollama has no chat model | "Ollama has no models yet. Run `ollama pull <model>`, then try again." | no |
| Any other status | "DeepSeek answered 404. Ziro may need an update." | no |

Texts use the status number only, never the answer's body, which could repeat the key. In a chat, a
401 from a connected provider says: "DeepSeek refused the saved login. Run `/login deepseek`."

### 7.9 Order of writing

Key first, then the entry, then the live registry. If saving the key fails, nothing else is written. The
default provider and model come last, when the user has picked a model.

First-run setup follows P7. The TUI wizard holds most answers back until the end, because a provider
saved without its model once left the two out of step. That stays true for the default pair. A checked
login is different: it changes nothing until it is used, and the model list needs it. The custom provider
form and the REPL setup already save at once today.

The live registry must **replace** an entry that is already there. Today `register_custom_providers` skips it, so a changed address would need a restart.

With no credential store, a key goes to the home's `.env` and the existing plain-text notice shows, as
decided in F57.

## 8. Browser sign-in and token refresh (after the first version)

### OpenRouter

`sign_in` gets a second method, `browser`. Ziro listens on a free `127.0.0.1` port, opens
`https://openrouter.ai/auth` with a PKCE challenge, and exchanges the code at
`https://openrouter.ai/api/v1/auth/keys`. Over SSH it leaves out `callback_url`, and the user pastes the
code from the page. The result is a normal key, stored as `OPENROUTER_API_KEY`. There is nothing to
refresh. The browser and headless parts of `tools/oauth.py` are reused.

### OpenCode, and any provider with expiring tokens

Starts only after OpenCode confirms ziro's own app name. Ziro does not use another app's name.

- **Flow.** Device code: ziro shows an address and a short code, and the user confirms in any browser.
  So it works over SSH.
- **Storage.** One value, `OPENCODE_OAUTH`, in the encrypted store: access token, refresh token and
  expiry. Tokens are never written to `.env`. With no credential store, the browser method is not
  offered, and the screen says why.
- **One account.** A new sign-in, by key or by browser, replaces the old one.
- **Reading.** `CliSecretStore.get("OPENCODE_API_KEY")` returns a valid access token and refreshes it
  first when needed. Core still asks for a name and gets a value. One thing in core must change then:
  the adapter must ask for each request, not once when it is built.
- **Refresh.** Five minutes before expiry. Under the store's file lock, ziro reads the value again
  first, because another ziro may have refreshed it. Refresh tokens work once, so two refreshes at the
  same time would sign the user out.
- **A refresh that cannot connect** keeps the old token while it is valid, and tries again.
- **A refused refresh** marks the login "sign in again". Ziro does not fall back to an exported key,
  because that may be another account.
- **Sign-out** asks the provider to cancel the token, waits 5 seconds at most, and always deletes the
  local copy. If cancelling failed, it says so.
- **Redaction** covers both tokens.
- **Homes.** Each home signs in for itself. A copied token would break both homes at the next refresh.

## 9. Model lists and limits

`CustomCapabilities` answers "yes" to everything and assumes 128000 tokens. Catalog entries get a real
source instead. It is cached for 24 hours like the others, except for Ollama, which is asked again
after 30 seconds.

| Shape | Fields used |
|---|---|
| `deepseek` | `context_window`, `max_output_tokens`, `input_modalities`, `effort` |
| `opencode` | `type`, `limit`, `capabilities`, `modalities`, `cost` |
| `ollama` | `/api/tags`, `/api/show`, `/api/ps` |

Today both adapters read their native provider's list for these answers, not the list of the provider in
use. For example, the OpenAI adapter sends a thinking level to every model, also to an Ollama model that
cannot think. So `build_adapter` must hand the provider's own source to the adapter. Ziro then sends a
thinking level only when the model has that level, and lowers it when it does not. This also carries "no
thinking" to DeepSeek: ziro sends nothing for `/think off` today, and DeepSeek then thinks anyway, so its
entries send `thinking: {"type": "disabled"}`. The user's own entries stay permissive.

- **OpenCode** shows only `type: "chat"`, and hides models that cost nothing, because they refuse other
  apps. Some free ones are also offered in exchange for training on the user's prompts.
- A failed read uses the models in the entry.

**Requests to OpenCode.** Two changes, for every `opencode.ai` address, so a user's own entry gets them
too:

- `x-opencode-session` carries the salted hash that ziro already makes for cache routing. Today it
  carries the raw chat id, which can contain the user's name. A `{thread_id}` that the user wrote
  into a header stays as it is.
- `User-Agent` is `ziro/<version>`.

## 10. Existing users

Nothing needs to be done, and no file is rewritten at launch.

| Setup today | After the update |
|---|---|
| A stored key for a native provider | The same |
| Only an exported key for a native provider | The same |
| Both, and they differ | The stored one is used. The notice shows once |
| A key in the home's `.env` | The same. The offer to encrypt it stays |
| A key in the home's `.env` and another in a trusted project's `.env` | The home's key is used now. The doctor says so |
| An own entry named `ollama` with a dummy key | Works. The dummy key can stay |
| An own entry for DeepSeek or OpenCode | Works, and keeps its own style and address |
| vLLM and other local servers through "Something else" | They still need a placeholder key. The docs say so |
| Going back to an older ziro | Entries load. Ollama needs the dummy key again. Zen and Go need their key under `OPENCODE_ZEN_API_KEY` or `OPENCODE_GO_API_KEY` |

## 11. Security

- **Untrusted projects.** `provider` and `model` in an agent's settings are already dropped
  (`DANGEROUS_KEYS`), and its `.env` is not loaded. The catalog is part of ziro, and the entries are read
  only from the home. Nothing in F61 reads a project file. A test holds this.
- **Agent tools.** Shell commands and the sandbox already treat `custom_providers.json` as protected. File
  tools refuse it only when the home folder is named `.ziro` or `.ziro-<name>`. A home with another name
  inside the work folder is open, and a changed address would receive the key. PR 1 adds the file name to
  the fixed deny list. `/login` is a command for the user. It is not a tool, so a model cannot call it.
- **Where a key can go.** Only to the host of its own entry and the fixed check addresses in the
  catalog. Key checks and model lists do not follow redirects. Section 4.5 stops two hosts from sharing
  a key name.
- **Screens and logs.** Key fields are masked. Nothing shows a part of a key. The wizard shows the last
  four characters today, and that goes away. Errors never include an answer's body.
- **Ollama on another computer** is allowed. With plain `http` and an address that is not this computer,
  the screen says: "Your chats will travel to this address without encryption."
- **Child processes.** As before, ziro does not copy a stored key into the environment.

## 12. Tests

All without network, with a fake HTTP transport.

- **Catalog:** ids and key names are valid, every address is `https` except Ollama's, and only Zen and Go
  share a key name.
- **Order:** stored over exported, home `.env` over exported, exported when nothing is stored, other
  secrets unchanged, and an SDK store unchanged. Both keys are redacted. Signing in and out again in one
  session brings the exported key back. A key from `.env` is never called exported.
- **Ready:** an exported `DEEPSEEK_API_KEY` alone is not ready. Ollama is ready only after connecting. A
  subagent route to Ollama is allowed without a key. `OPENAI_API_KEY` never reaches the Ollama address.
- **Pairs:** `claude-*` and `gpt-*` on Zen stay on Zen from `/model`, from a tier, from an agent that names
  both, in summaries and memory reflection, after a restart and after a resume, in the TUI and the REPL. Today's behaviour between the native three is unchanged.
- **Sign-in:** every row of 7.8, the order in 7.9, a store that refuses, a broken
  `custom_providers.json`, both clashes in 4.5, and a changed address without a restart.
- **Secrets:** a marker key never appears in logs, errors, output or arguments.
- **Sign-out:** every row of 7.7. A chat that is signed out and in again keeps its provider, model and
  history. A message in between reaches no provider.
- **List:** connected providers first, with the right marks for this chat, the default and an exported key.
- **Homes:** two homes with different accounts, running at the same time.
- **Trust:** an untrusted project with provider settings, a `.env` and a `custom_providers.json`
  changes nothing.
- **Old files:** today's `custom_providers.json` examples load the same.
- **Screens:** snapshots of the list, the key screen, Ollama and sign-out, made on Linux. One full run of
  first-run setup in the TUI, the REPL and `ziro login`.
- **By hand, once per provider,** before its PR merges: a real chat with a tool call and thinking. Keys
  come through the secret card, and paid calls are asked for first.

## 13. Pull requests

Each one can ship alone. The docs change with the behaviour.

| PR | Content | The user sees |
|---|---|---|
| 1 | Catalog, `provider_ready`, the new fields and key names, safe writing of the file and its place on the deny list, keyless connection, default provider and model | Nothing new |
| 2 | Provider and model stay together (section 6) | `/model` on a gateway stays on it |
| 3 | The record of where a key comes from, the new write path and order, both keys redacted, the notice, the doctor check. Updates `reference/environment`, `guides/configuration` and AGENTS.md | The stored login wins |
| 4 | Model lists and limits for DeepSeek, OpenCode and Ollama, and adapters that use them. Session hash and User-Agent | Better limits for OpenCode users |
| 5 | The sign-in steps without a screen, `ziro login` and `ziro logout`, the REPL and its setup | Login in the terminal |
| 6 | The TUI list and screens, first-run setup, `/login`, `/logout`, `/settings` | The full flow |
| 7 | `guides/providers` and `quickstart` rewritten, the dummy Ollama key removed from the docs, a full test run | The new guide |
| 8 | OpenRouter in the browser | Later |
| 9 | OpenCode in the browser, with token refresh | Later, after OpenCode confirms |

PRs 2 and 3 do not depend on PR 1. PR 4 needs 1. PR 5 needs 1 to 4. PR 6 needs 5.

F61 is done after PR 7. Then every point under "Done when" in #331 is met.

## 14. Risks

- **A switched account.** Someone who exports a work key and has an old private login stored will now use
  the private one. The notice and the list show it. A headless run does not, so the release notes must
  say it clearly.
- **Providers change.** Addresses and terms were read on one day. A moved address needs a ziro release.
- **The Anthropic style on other providers** is not tested with a real key yet. If it fails for one, its
  catalog entry changes to the OpenAI style, and the OpenAI adapter must then send the thinking text
  back.
- **Small Ollama contexts.** At 4096 tokens, ziro's own instructions may not fit. The warning is clear,
  but does not stop the user.

## 15. Left to the builder

File and function names, the exact layout within the sketches, how the three front-ends share the
sign-in steps, and the search behaviour of the list. The Python module for the steps must stay free of
config imports, like the rest of `onboarding/`.
