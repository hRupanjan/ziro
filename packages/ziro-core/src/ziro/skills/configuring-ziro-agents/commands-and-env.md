# Commands and environment variables

## In the terminal

| Command | Does |
| --- | --- |
| `ziro` | Start. First run: setup |
| `ziro init [--agent ID] [--flavour NAME] [--force]` | Make `.ziro/` in this folder and trust it |
| `ziro setup` | Connect a provider, choose a model and a theme |
| `ziro agents list` | All agents, their model and their folder |
| `ziro agents add ID [--name] [--description] [--model] [--template ID] [--no-copy]` | New agent in `~/.ziro` |
| `ziro agents remove ID` | Delete your agent, or your changes to a bundled one |
| `ziro agents enable ID`, `disable ID` | Show or hide |
| `ziro agents set-default ID` | Default agent |
| `ziro agents set-model ID MODEL`, `set-provider ID PROVIDER` | `none` clears it |
| `ziro agents add-subagent ID [--name] [--description] [--model] [--tools] [--namespaces] [--skills]` | New subagent |
| `ziro agents remove-subagent ID` | Delete it |
| `ziro agents sync-launch` | Write the agent list for VS Code |
| `ziro config doctor [--json] [--project DIR]` | Check every settings file. Exit code 1 on errors |
| `ziro config copy-chats [--yes]` | Copy chats after changing `data.location` |
| `ziro login [PROVIDER] [--model M] [--address URL] [--use-exported]` | Sign in and pick the default model. The user types the key there, never in a chat |
| `ziro logout [PROVIDER]` | Delete the saved key of a provider |
| `ziro secrets list`, `set NAME`, `delete NAME`, `migrate`, `keygen` | Secret store of this home |
| `ziro homes` | All homes and the names of their secrets |
| `ziro usage [today\|7d\|30d\|all] [--json]` | Token counts and reported costs for this home (default 30 days) |
| `ziro plugin ...` | `list`, `install`, `update`, `retrust`, `enable`, `disable`, `info`, `config`, `trust`, `untrust`, `validate`, `remove`, `marketplace` |
| `ziro flavour` | Pick a flavour, then start |
| `ziro migrate-config [--dry-run]` | Fold old split files into `settings.yaml`. Keeps copies ending in `.migrated` |
| `ziro schema` | Write or check the JSON Schemas (for work on Ziro itself) |
| `ziro upgrade [--version V] [--testpypi] [--list] [--rollback]` | Newest, another or the last version |

`--home NAME` or `--home PATH` before any of these uses another home folder. The `ziro agents` commands write to
the user layer. If a project sets the same value, they say so and exit with 1.

Options at the start: `--agent`, `--flavour`, `--mode`, `--think`, `--theme`, `--user`, `--resume ID` (same as `--thread`),
`--fork-session`, `--attach FILE`, `--voice`, `--plugin-dir PATH`, `--no-tui`. Without a chat window:
`ziro -p "question"`, with `--json` and `--output-style`. There, everything that would ask is refused.

In a source checkout, put `uv run` in front.

## In a chat

| Command | Changes |
| --- | --- |
| `/agent`, `/model`, `/think`, `/mode` | This chat: agent, model, effort, mode |
| `/usage [today\|7d\|30d\|all]` | Token counts and reported costs (default this chat) |
| `/login`, `/logout` | Sign in, switch providers or sign out in full-screen or plain chat |
| `/settings`, `/secrets` | Manage providers and settings, manage stored secrets |
| `/theme`, `/output-style`, `/voice` | Look and sound |
| `/mcp`, `/lsp`, `/plugins`, `/reload-plugins` | Servers and plugins |
| `/capability add ID` | Install and switch on `shell`, `fs_write`, `webfetch`, `voice-local` or `guardrails-local` |
| `/skills`, `/reload-skills`, `/memory`, `/queue` | Look at and tidy these |
| `/user`, `/thread` | Another person's memory, another chat |

These are for the person: an agent cannot type them.

## Environment variables

Settings files are the better place. Use a variable for a server, for CI or for one run.

**Only from the real environment.** In a `.env` file these are ignored:
`ZIRO_HOME`, `ZIRO_WORKSPACE`, `ZIRO_PROJECT`, `ZIRO_DATA_LOCATION`, `ZIRO_TRUST_ALL`, `ZIRO_PLUGIN_DIRS`,
`ZIRO_SECRET_STORES`, `ZIRO_SECRETS_KEY`, `ZIRO_SECRETS_KEY_SOURCE`, `ZIRO_SECRETS_PASSPHRASE`, `CLAUDE_CONFIG_DIR`.

**From the environment, a trusted project's `.env`, or `~/.ziro/.env`** (in that order):

| Variable | For |
| --- | --- |
| `ZIRO_LLM_PROVIDER` | Default provider |
| `<PROVIDER>_API_KEY` | Key, used when this home has none. Better: the secret store, which wins |
| `<PROVIDER>_MODEL` | Default model |
| `<PROVIDER>_PLANNING_MODEL`, `_EXECUTION_MODEL`, `_FAST_EXECUTION_MODEL` | Tiers |
| `ZIRO_REASONING_EFFORT` | Default effort |
| `ZIRO_MAX_RETRIES`, `ZIRO_RETRY_BASE_DELAY` | Retries of model calls |
| `ZIRO_RECURSION_LIMIT` | Steps per turn, beats `tools.recursion_limit` |
| `ZIRO_TIME_BUDGET` | Seconds for one run |
| `ZIRO_STRICT_SECURITY` | `1`: refuse risky agents |
| `DATABASE_URL` | Postgres instead of local files |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | Tracing |
| `OPENROUTER_BASE_URL`, `OPENROUTER_HEADERS`, `OPENROUTER_APP_URL`, `OPENROUTER_APP_TITLE` | OpenRouter |
| `ZIRO_RAG_RERANK`, `ZIRO_ONNX_THREADS`, `ZIRO_EMBEDDINGS_OFFLINE` | Document search |
| `ZIRO_NO_UPDATE_CHECK`, `ZIRO_DISABLE_PLUGIN_AUTOUPDATE` | Fewer network calls |
| `ZIRO_PLUGIN_PREFER_HTTPS`, `ZIRO_PYPI_HOST` | Networks behind a proxy |

A `.env` lies in plain text. `ziro secrets migrate` moves its keys to the store.
