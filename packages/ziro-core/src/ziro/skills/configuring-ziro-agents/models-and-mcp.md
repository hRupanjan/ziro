# Models, providers, secrets, MCP servers

## Provider and model

Ask the user to run `ziro login` or type `/login` in chat, then pick a provider and model.
The chat command changes this chat and the default for new chats. `/logout` signs out.
Never ask the user to paste a key into chat.

- `openrouter`, `anthropic` and `openai` also work with an exported key alone.
- For `deepseek`, `opencode-zen` and `opencode-go`, connect in each home. With an exported key,
  use `ziro login <provider> --use-exported`. Zen and Go share `OPENCODE_API_KEY`.
- For `ollama`, confirm the server address and choose an installed model with tools. Neither
  the chat nor its subagents need a key.

Keep the provider and model together when setting an agent's default.

```bash
ziro agents set-provider researcher openrouter
ziro agents set-model researcher google/gemini-3.5-flash
ziro agents set-model researcher none      # back to the default
```

or in the file:

```yaml
# ~/.ziro/agents/researcher/settings.yaml
meta:
  provider: openrouter
  model: google/gemini-3.5-flash
  reasoning_effort: "off"
```

Without `provider`, Ziro uses `ZIRO_LLM_PROVIDER`. If unset, it tries `openrouter`, `anthropic` and
`openai` in order, then the first connected entry with a model in this home's `custom_providers.json`.
For an entry, `<PROVIDER>_MODEL` takes priority over its first listed model. Use `/model` to pick a
model for this chat and `/model info` to check it. The doctor cannot check a model id.
`reasoning_effort` is `high`, `medium`, `low`, `xhigh`, `max` or `"off"` (with quotes).

**Tiers.** Instead of an id, a setting can say what kind of model it needs: `${PLANNING_MODEL}`,
`${EXECUTION_MODEL}` or `${FAST_EXECUTION_MODEL}`. Each provider fills in its own, so changing the provider does
not break anything. Use tiers for subagents. Set them with `<PROVIDER>_PLANNING_MODEL` and so on, or here:

```yaml
# ~/.ziro/models.yaml
tiers:
  openrouter:
    planning: anthropic/claude-sonnet-5
    execution: google/gemini-3.5-flash
capabilities:
  openrouter:
    google/gemini-3.5-flash:
      vision: true
long_context_tokens: 200000
```

`capabilities` corrects what Ziro believes about a model: `vision`, `reasoning`, `tools`, `long_context`,
`context_length`, `max_output`.

`cache` in the same file is about prompt caching: `enabled` (default `true`) caches the prompt of Claude models,
`ttl` is `5m` (default) or `1h` (a cache write then costs twice the input price instead of 1.25 times), and
`routing_hints` (default `true`) sends OpenAI and OpenRouter a key that keeps a chat on one cache.

**Model for subagents:** the `model` in its file, else `subagents.model_defaults` of the parent:

```yaml
# ~/.ziro/agents/default/settings.yaml
subagents:
  model_defaults:
    default:                      # any subagent, or its id
      openrouter:
        model: ["${FAST_EXECUTION_MODEL}"]
```

**Your own endpoint** (vLLM, a gateway, a local server). Choose **Something else** in `/login`.
If the server needs no key, enter a placeholder such as `unused`. The form saves the entry in
`~/.ziro/custom_providers.json`.

```json
{
  "my-gateway": {
    "style": "openai",
    "base_url": "http://localhost:8000/v1",
    "headers": {},
    "models": ["qwen3-32b"]
  }
}
```

`style` is `openai` or `anthropic`. Its key has the name `MY_GATEWAY_API_KEY` (upper case, other characters
become `_`) and goes into the secret store, never into `headers`.

## Secrets

```bash
ziro secrets set OPENROUTER_API_KEY    # asks for the value, nothing is shown
ziro secrets list                      # names only
ziro secrets delete OLD_TOKEN
ziro secrets migrate                   # moves the keys from this home's .env into the store
```

In a chat: `/secrets`, `/secrets set NAME`. **The person types the value**: do not ask for it, do not put it in a
command, a file or the chat. A script may pipe it in from a password manager.

- Values are encrypted in `<home>/secrets.enc`. The key is in the system's credential store (Windows Credential
  Manager, macOS Keychain, Secret Service). On a server without one, the service manager sets either
  `ZIRO_SECRETS_KEY` (made with `ziro secrets keygen`), or `ZIRO_SECRETS_KEY_SOURCE=passphrase` **and**
  `ZIRO_SECRETS_PASSPHRASE`. The passphrase alone is ignored.
- **Scope is the home folder**, so one store serves all projects. To keep the keys of one client apart, use a
  separate home: `ziro --home clientA secrets set GITHUB_TOKEN`, then `ziro --home clientA`. `ziro homes` lists them.
- A provider key in the store beats the same key in the environment, in headless runs too. For any other name, such as
  `GITHUB_TOKEN`, the environment beats the store. `ziro config doctor` lists the exported keys that are not used.
- `ZIRO_SECRET_STORES=file,vault` adds another source: `vault` is a Python package's entry point in the group
  `ziro.secret_stores`, a function that takes the home folder and returns a store.
- Nothing gets a secret by itself: an MCP server lists it in `secrets`, a shell in `shell.secrets`.

## MCP servers

**1. Define the server once**, in the layer's `settings.yaml`. **2. Let an agent use it** with `mcp.enable`.
Without step 2 nothing connects.

A local program that needs a token:

```yaml
# ~/.ziro/settings.yaml
mcp:
  servers:
    tickets:
      transport: stdio
      command: npx
      args: ["-y", "@example/tickets-mcp"]
      secrets: [TICKETS_TOKEN]
      env:
        TICKETS_URL: https://tickets.example.com
      timeout_s: 60
      allowlist: [search_tickets, read_ticket]
```

```yaml
# ~/.ziro/agents/default/settings.yaml
mcp:
  enable: [tickets]
```

Then the person runs `ziro secrets set TICKETS_TOKEN`. The program finds the value in the environment variable
of the same name, so use the name from the server's own documentation. It sees no other key. `env` is for
values that are not secret. `inherit_env: true` would hand over every key: do not use it.

A server on the network, with sign-in:

```yaml
# ~/.ziro/settings.yaml
mcp:
  servers:
    wiki:
      transport: streamable_http
      url: https://mcp.example.com/mcp
      auth:
        type: oauth
        client_id: ziro-cli
        scopes: [read]
```

Ziro opens the browser, or shows a code when there is none, and keeps the token in the home folder.

If a network server accepts only a fixed token, the header can name a variable:
`headers: { Authorization: "Bearer ${WIKI_TOKEN}" }`. **That reads the real environment or `.env`, not the secret
store.** Say so, prefer OAuth or a local server with `secrets`, and never write the token itself.

| Key | For |
| --- | --- |
| `transport` | `stdio`, `streamable_http`, `sse`, `websocket` |
| `command`, `args`, `env`, `secrets` | `stdio` only |
| `url` | All others. `headers` and `auth` for `streamable_http` and `sse` |
| `enabled`, `timeout_s`, `allowlist` | All. `allowlist` keeps only the named tools |

- `mcp.enable` and `mcp.deny` take patterns such as `"team-*"`. `mcp.servers` inside an agent defines a server for
  that agent only.
- Tools are named `<server id>:<tool>` and ask for approval by default. After the person agreed, allow only the
  reading ones: `permissions.allow: ["tickets:search_tickets"]`, plus the entries that list already had.
- The id must not be a built-in namespace: `rag`, `memory`, `tasks`, `fs`, `fs_write`, `handoff`, `webfetch`,
  `websearch`, `clarify`, `mode`, `shell`, `subagent`, `lsp`, `system`, `code`. Such a server is not started.
- A stdio server runs outside the sandbox with the person's rights. Install only what they trust.
- Paths in `args` must be absolute. `${PROJECT_ROOT}` is Ziro's own folder, not the person's project.

**Check it:** `ziro config doctor`, then start a new chat and open `/mcp`: the server must be connected and list its
tools. A server that fails to start does not stop the chat, it is only missing.
