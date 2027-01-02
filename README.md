<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://ziro-agent.com/ziro-logo-full-dark.png">
    <img src="https://ziro-agent.com/ziro-logo-full-light.png" alt="Ziro" width="300">
  </picture>
</p>

<p align="center">
  <a href="https://pypi.org/project/ziro/"><img src="https://img.shields.io/pypi/v/ziro" alt="PyPI"></a>
  <a href="https://github.com/hRupanjan/ziro/blob/master/LICENSE"><img src="https://img.shields.io/pypi/l/ziro" alt="License"></a>
  <a href="https://pypi.org/project/ziro/"><img src="https://img.shields.io/pypi/pyversions/ziro" alt="Python versions"></a>
  <a href="https://github.com/hRupanjan/ziro/actions/workflows/tests.yml?query=branch%3Amaster"><img src="https://github.com/hRupanjan/ziro/actions/workflows/tests.yml/badge.svg?branch=master&event=push" alt="Tests"></a>
</p>

Leave an AI agent alone and it can delete your work; make it ask about everything
and you end up babysitting it, then explaining your project again the next morning.
Ziro lets you set which actions run, which wait for your yes and which are refused,
in settings files you can read and change, and it remembers your project between
sessions.

<p align="center">
  <a href="https://ziro-agent.com/ziro-launch.mp4"><img src="https://ziro-agent.com/ziro-demo.gif" alt="Drawn clip from the Ziro launch film: an agent deletes your files while you are away. Then the same moment with Ziro, which asks before deleting the to-do list. You say no, and it stays." width="720"></a>
  <br>
  <a href="https://ziro-agent.com/ziro-launch.mp4">Watch the full film (68 seconds, with sound)</a>
</p>

Ziro is an open-source AI agent for coding and research in your terminal, with
persistent memory, RAG, progressive tool
loading, subagents, MCP support, a skills library, configurable guardrails, and
automatic context compaction. Runs on **OpenRouter, Anthropic, OpenAI, or any
OpenAI/Anthropic-compatible endpoint** you point it at.

Two runtime modes, no config switch: SQLite + FAISS for local dev, PostgreSQL +
pgvector when `DATABASE_URL` is set.

## Install

The install script needs only Python 3.11.9 to 3.14 and creates an isolated
environment. No pipx, no uv, no admin rights.

```bash
# macOS / Linux
curl -fsSL https://ziro-agent.com/install.sh | bash
```

```powershell
# Windows
iwr -useb https://ziro-agent.com/install.ps1 | iex
```

Both take `--version <v>`, `--uninstall`, and `--help`. Already have a Python
environment you like? `pip install ziro` works too.

## First run

```bash
ziro
```

With no arguments, `ziro` walks you through setup in the TUI: an API-key wizard
(get one at [openrouter.ai/keys](https://openrouter.ai/keys)), then optional
model / theme / advanced sections, then user, thread, and agent pickers, then
straight into chat. Re-run it any time with `ziro setup`.

```bash
ziro --user alice                          # skip the user picker
ziro --user alice --agent researcher       # pick an agent up front
ziro --user alice --flavour engineering    # scope to a workspace flavour
ziro --user alice --thread alice_abc12345  # resume a past conversation
ziro --user alice -p "summarize ./notes"   # headless: one turn, print, exit
ziro --user alice -p "..." --json          # headless, machine-readable
ziro --plugin-dir ./my-plugin              # try a plugin folder or .zip for this session only
```

User ids are 1-64 characters of `[A-Za-z0-9_-]`.

## Features

**Agents and workspaces**

- **Multi-agent**: run as one of several named agents, each with its own persona,
  model, provider, tools, MCP servers, guardrails, permissions, and compaction
  policy. Per-agent on/off flags.
- **Flavours**: a workspace container chosen once at launch (`chat`, `development`,
  `engineering`, `research`, `safe`) that scopes which agents and threads you see, shares one
  memory across the team, and layers a policy overlay plus a dominant persona on
  top of its members.
- **Subagents**: delegate a self-contained subtask to a child agent in isolated
  context. Each is a single-file `*.agent.md` definition (persona plus scoped
  tools and skills) whose permissions are intersected with the parent's, never
  widened. Nine ship built in, including `scout`, `solver`, `reviewer`, `tester`,
  and `fact_checker`. Children can run in the background and report back
  unprompted when they finish.
- **Execution modes**: switch an agent live between `normal`, `plan` (read-only,
  with an explicit approval gate before anything runs), `ask` (confirm each write
  or command), and `auto`. Modes overlay the permission layer, so they compose
  with whatever policy the agent already has.

**Memory and context**

- **Long-term memory** for user-scoped and agent-scoped facts, persisted across
  sessions, plus per-project memory keyed to the workspace.
- **Thread resumption**: pick up any prior conversation by id, with AI-generated
  thread titles.
- **Context compaction**: older turns fold into a running summary as a request
  nears the model's window; recent turns stay verbatim. YAML-driven and
  model-aware, so the budget math tracks the actual context length.
- **RAG**: semantic search over indexed documents (`.txt`, `.pdf`, `.md`,
  directories).
- **Skills library**: index `SKILL.md` files; the agent retrieves relevant skills
  and loads their reference files on demand.

**Tools**

- **Progressive tool loading**: tools are deferred by default. The LLM discovers
  and activates only what it needs via `search_tools` / `load_tools`, so a large
  registry costs no context until it is used.
- **Tools called from code** (optional, off by default): with `code.mode: mixed`, the
  agent can write a Python script that calls its tools and returns only what matters.
  Permissions apply to every call. Needs `pip install "ziro[code]"`; tested on
  Linux, untested on macOS, off on Windows, and not yet measured with real models. See
  [the guide](https://github.com/hRupanjan/ziro/blob/master/docs/programmatic-tool-calling.md).
- **Filesystem**: `read_file`, `grep`, and `glob_files` as always-on core tools,
  plus `write_file` / `edit_file`, which the permission policy can gate. Pure stdlib, identical on Windows and
  POSIX, confined to the project root.
- **Shell**: an optional `run_shell` that runs real commands on the host or in a
  Docker sandbox, with a cross-platform bash mode so pipes, quoting, and heredocs
  behave the same everywhere. Background execution is supported, and durable
  background shells survive a restart.
- **Web**: SSRF-guarded `web_fetch(url)` and a `web_search` backed by DuckDuckGo
  (keyless) or your own SearXNG.
- **MCP**: connect external MCP servers over stdio, SSE, streamable HTTP, or
  WebSocket, with OAuth. Persistent sessions cut per-call latency and a failing
  server never takes the rest down.
- **Plugins**: install Claude Code plugins from a git URL, a local path, or a
  marketplace, and use their skills, agents, prompt-macro commands, MCP servers,
  and hooks. Third-party code is trust-gated: shell hooks and stdio-MCP
  subprocesses stay inert until you consent, and editing any file revokes trust.
  Reads the native `~/.claude/plugins` layout, so nothing needs re-authoring.
  `--plugin-dir <folder|.zip>` (repeatable, or `ZIRO_PLUGIN_DIRS`) loads a plugin for
  one session as `inline/<name>`, replacing an installed plugin of the same name; it
  stays untrusted until `/plugins trust inline/<name>`. `ziro plugin validate <dir>`
  checks a plugin or marketplace folder (`--strict`, `--json`).

**Safety**

- **Tool permissions**: per-agent allow / deny / ask policy over tool and
  namespace globs. An `ask` triggers human-in-the-loop approval with
  allow-once, allow-thread, or allow-always memory. The `default` agent asks
  before shell commands and writes. The specialists (`coder`, `researcher`,
  `analyst`, `writer`) run the shell or file tools they have without asking; add
  `ask` rules or `shell.mode: sandbox` to change that.
- **Guardrails**: configurable input and output guards (regex injection, ML
  classifier, PII via Presidio, Llama Guard content safety), all YAML-driven.
- **Hooks**: declarative lifecycle interception across 25 events, with Python or
  shell callables and glob matchers. Powers permission gating, shell audit, and
  loop detection.
- **Containment for autonomous agents**: agents that hold shell and write access
  do not hold web tools, cannot write to the control plane (secrets, policy
  files, `.git`), and run behind always-on egress and loop guards.
- **OS sandbox**: with the default `srt` backend, `shell.mode: sandbox` runs
  every command, background shell and plugin monitor it starts behind
  [`srt`](https://github.com/anthropics/sandbox-runtime), Anthropic's
  sandbox-runtime: writes only inside the workspace and scratch, credential
  directories unreadable, network off unless you allowlist domains. It fails
  closed when the backend cannot start, so a command never falls back to the
  host. An `/agent` switch into a sandboxed agent stops host monitors, which
  restart inside the sandbox on the next turn; a background shell keeps the
  boundary it started in. Needs Node 22.12+ and `srt` 0.0.83+
  (`npm install -g @anthropic-ai/sandbox-runtime`; on Linux also bubblewrap,
  socat, ripgrep; on Ubuntu 24.04+ allow user namespaces with
  `kernel.apparmor_restrict_unprivileged_userns=0` and unload the
  `bwrap-userns-restrict` AppArmor profile). On macOS, HTTPS clients that verify
  certificates through the system trust service (system `curl`, Go programs such
  as `gh`) fail certificate checks inside the sandbox: `srt` blocks that service
  unless its weaker network isolation is enabled, which Ziro does not do. The
  permission gate, `ask` approvals and the deny list stay the first control.

**Interface**

- **Interactive TUI**: transcript with live token streaming, a todo and
  active-tools side pane, a context-usage meter, an MCP control panel, approval
  and question modals, and four themes. Paints in about 1.6 seconds and is usable
  while the engine builds on a background thread; anything you type early is
  queued and runs in order.
- **Token and cost stats** in `/usage` and `ziro usage` show cached input, new
  input and output, plus costs when the provider reports them.
- **Steering and branching**: correct a running turn with `/steer`, edit what
  waits in the `/queue`, branch a conversation with `/fork`, or ask a `/side`
  question that is not saved.
- **Slash commands** dispatched before the LLM, so they cost no model call and do
  not pollute the transcript.
- **Human handoff and clarifying questions**: the agent can pause a turn for a
  human operator, or ask 1-4 structured multiple-choice questions and fold the
  answers back in.
- **Local voice**: optional push-to-talk speech I/O with faster-whisper STT and
  Piper TTS, fully on-device, no cloud key required.
- **Python SDK**: `create_agent()` runs the same engine in your own app, with
  your tools, storage, and secret store.
- **Headless and queued**: single-turn `-p` output (text or JSON), plus a
  background worker pool that survives restart.
- **Observability**: Langfuse and LangSmith tracing, both optional.

## Environment variables

### API keys are stored encrypted

The setup wizard, `ziro login` and `/settings` store provider API keys (`OPENROUTER_API_KEY`,
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and `<LABEL>_API_KEY` for a custom
provider) in `secrets.enc` in your ziro home (`~/.ziro`, or `$ZIRO_HOME`), not
in `.env`. The file is AES-GCM encrypted; its key lives in your OS credential
store (macOS Keychain, Windows Credential Manager, Secret Service on Linux).
Keys are read when a client is built and never put in the process environment,
so MCP servers and shell commands do not inherit them. Other values in `.env`,
including API keys ziro does not use itself (such as one an MCP server reads),
stay where they are.

```bash
ziro login                            # pick a provider, paste its key, pick a model
ziro logout openrouter                # delete the saved key
ziro secrets set OPENROUTER_API_KEY   # hidden prompt, or piped on stdin
ziro secrets list                     # names only, never values
ziro secrets delete OPENROUTER_API_KEY
ziro secrets migrate                  # move provider keys out of an existing ~/.ziro/.env
```

On a machine with no credential store (CI, containers, headless Linux), a key
you save is written to `.env` in plaintext as before, and ziro warns at start
with the fix: set `ZIRO_SECRETS_KEY` to the output of `ziro secrets keygen` in
the environment ziro runs in, then run `ziro secrets migrate`. A provider key
stored in this home is used before one exported as an environment variable;
`ziro logout <provider>` goes back to the exported one. ziro never passes
`ZIRO_SECRETS_KEY` on to child processes, and neither it nor
`ZIRO_SECRET_STORES` can be set from a `.env` file.

Each home keeps its own secrets, plugin secrets included, so two homes
(`ZIRO_HOME=~/.ziro-work` and the default) can hold different keys for the same
provider or plugin.

**Other secret managers.** `ZIRO_SECRET_STORES` lists where ziro looks for
stored keys, in order (default `file`, the encrypted store). Any other
name is a Python package that registers a `ziro.secret_stores` entry point: a
factory that takes the home directory and returns an object with
`get(name) -> str | None` and `names() -> list[str]`. That is how an AWS
Secrets Manager, Vault or 1Password source plugs in without ziro depending on
its SDK, for example `ZIRO_SECRET_STORES=aws,file`. `ziro config doctor`
reports a source that does not load.

**Several homes.** `ziro --home work` runs on `~/.ziro-work` (or `--home PATH`),
with its own settings, plugins and secrets. `ziro homes` lists the homes and
their secret names, never values. Inside a session, `/secrets` lists, sets
(hidden input) and deletes this home's secrets.

**Keys reach child processes only by grant.** A user MCP server gets the OS
basics, proxy settings and npm/virtualenv variables, plus the secrets its config
names: `secrets: [GITHUB_TOKEN]`. `run_shell` gets the names in the agent's
`shell.secrets` list, and the approval prompt shows them. Known secret values
and common key shapes are replaced with `[secret:NAME]` in tool results, logs
and Langfuse traces.

**Upgrading: MCP servers that read a token from your environment.** Before
this release a user MCP server inherited your whole environment, so a server
that needed `GITHUB_PERSONAL_ACCESS_TOKEN` simply found it. Now it starts
without it. To move a server:

1. Run `ziro config doctor`. It lists every user stdio server that names no
   `secrets` and no `env`.
2. Store the value once: `ziro secrets set GITHUB_PERSONAL_ACCESS_TOKEN`.
3. Grant it to the server in `settings.yaml`:

   ```yaml
   mcp:
     servers:
       github:
         command: npx
         args: [-y, "@modelcontextprotocol/server-github"]
         secrets: [GITHUB_PERSONAL_ACCESS_TOKEN]
   ```

To keep the old behaviour while you migrate, add `inherit_env: true` to the
server. It passes every environment variable, keys included; ziro logs a
warning each session and the doctor keeps flagging it.

**Embedding ziro (SDK).** The library never reads the encrypted file or the
keyring. Pass a store and every key that agent reads comes from it, and only
from it:

```python
class MyStore:
    def get(self, name: str) -> str | None: ...   # e.g. fetch from your vault
    def names(self) -> list[str]: ...

agent = create_agent(secret_store=MyStore())
```

That covers the main model, summarizer, reflection, thread titles,
guardrails, hook prompts and subagents. Without `secret_store=` an agent
reads the process environment, or whatever store the host installed with
`ziro.secrets.set_default_secret_store`.
Sensitive plugin options are held only if the host installs a plugin secret
store with `ziro.secrets.set_plugin_secret_store`; the ziro CLI installs the
OS keyring. To read keys and plugin options the way the CLI does, call
`ziro_cli.secrets_store.install()` once at startup.

Any process running as your user can ask the credential store for the key, so
the encryption protects a copied file, not a live session; the OS sandbox (F53)
is what keeps agent commands away from the credential store.

| Variable | Required | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | Yes* | LLM access via OpenRouter (*only when the active provider is `openrouter`) |
| `OPENROUTER_MODEL` | No | Model override (default: `google/gemini-2.5-flash-lite`) |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | No | Key for the `anthropic` / `openai` provider (with `ANTHROPIC_MODEL` / `OPENAI_MODEL`) |
| `<LABEL>_API_KEY` | No | Key for a custom provider named `<label>` in `custom_providers.json` under your home (`~/.ziro`, or `$ZIRO_HOME` when set) |
| `ZIRO_LLM_PROVIDER` | No | Global default provider when an agent pins no `provider:` (default: the first of OpenRouter, Anthropic and OpenAI that has a key) |
| `OPENROUTER_PROVIDER` | No | OpenRouter host routing, a JSON object sent as the request's `provider` field (e.g. `{"ignore": ["Cohere"]}`) |
| `ZIRO_TIME_BUDGET` | No | Seconds this run may take. When set, every model call ends with a "time left" note, and a "finish now" one in the last 20%. A subagent counts down its own window instead: how long its parent waits for it (`subagents.timeout_s`), capped by the run's time left. For harnesses that kill the run at a deadline; unset in normal use |
| `ZIRO_REASONING_EFFORT` | No | Extended reasoning: `low` / `medium` / `high` (empty disables) |
| `DATABASE_URL` | No | Enables the production PostgreSQL + pgvector backends |
| `ZIRO_SECRETS_KEY` | No | The secret store key (urlsafe base64 of 32 bytes, from `ziro secrets keygen`) for a machine with no OS credential store. Process environment only |
| `ZIRO_SECRET_STORES` | No | Secret sources to read after the environment, in order (default `file`); other names are `ziro.secret_stores` entry points. Process environment only |
| `ZIRO_SECRETS_KEY_SOURCE` | No | Where the secret store key comes from: `keyring` (default), `passphrase` (scrypt, asked once per session), `env` (`ZIRO_SECRETS_KEY`), or a `ziro.key_sources` entry point (KMS, Vault). Process environment only |
| `ZIRO_SECRETS_PASSPHRASE` | No | The passphrase for `ZIRO_SECRETS_KEY_SOURCE=passphrase` in scripts; removed from the environment at startup. Process environment only |
| `ZIRO_STRICT_SECURITY` | No | Force-inert all dangerous plugin components, fail-closed |
| `ZIRO_PLUGIN_DIRS` | No | Absolute plugin folders or `.zip` files to load for the session (what `--plugin-dir` sets); relative entries are ignored |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | No | Langfuse observability |
| `LANGFUSE_HOST` | No | Langfuse host (default: `https://cloud.langfuse.com`) |
| `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY` | No | LangSmith tracing |

Model tiers are also supported: set `<PROVIDER>_PLANNING_MODEL`,
`<PROVIDER>_EXECUTION_MODEL`, or `<PROVIDER>_FAST_EXECUTION_MODEL` and reference
them as `${EXECUTION_MODEL}` in any agent's `model:` field.

## Slash commands

Typed into a running session and dispatched before the LLM.

| Command | Purpose |
|---|---|
| `/help` (`/h`) | List commands grouped by category |
| `/user [id]` | List users, or switch user (fresh thread, separate memories) |
| `/agent [id]` | Switch agent (rebuilds the session, fresh thread) |
| `/thread [n\|id\|new]` (`/threads`, `/resume`) | List, resume, or start threads |
| `/new` (Ctrl+N) | Start a fresh thread |
| `/model [id\|info]` | Switch the model, rebuilding the LLM; `info` shows its capabilities |
| `/login [provider]` (`/connect`), `/logout [provider]` | Sign in to a provider or out of it, in the plain chat (in the full-screen chat, run `ziro login` in a terminal) |
| `/settings` | Edit API key, model, theme, Langfuse, and database |
| `/think <high\|medium\|low\|off>` | Set reasoning effort live |
| `/memory` | Show and manage project memory |
| `/scratch` | Show the per-thread scratchpad |
| `/usage [today\|7d\|30d\|all]` | Show tokens and reported costs for this chat or a period |
| `/tasks` | List the thread's running background shells and subagents |
| `/voice [on\|off]` | Toggle push-to-talk voice I/O |
| `@path` | Reference a file, folder, or image inline, e.g. `explain @src/app.py and @docs/shot.png` |
| `/mcp [server]` | Show MCP servers (TUI: control panel, Ctrl+O) |
| `/lsp` | Show plugin language servers and their state |
| `/capability [list\|add\|remove]` | Manage optional capabilities and their models |
| `/skills` | Show reachable skills, tagged `bundled` / `workspace` / `plugin` |
| `/plugins` (`/plugin`) | Plugin panel; `install <src>` → `confirm [safe]`, `update`, `remove`, `info`, `enable`, `disable`, `marketplace …`, `reload` |
| `/stop` (`/halt`) | Abort the turn in flight (Ctrl+S) |
| `/steer <message>` | Correct the turn in flight at its next safe point; with no turn running, send it as a normal turn |
| `/queue [drop <id\|all>\|edit <id> <text>\|up <id>]` | List, drop, edit, or reorder what waits for the next turn |
| `/save [path]` | Save the transcript to JSON |
| `/quit` (`/exit`, `/q`) | Exit the session |

## Managing agents and plugins

```bash
ziro plugin install https://github.com/owner/some-plugin.git   # or a local path
ziro plugin marketplace add acme https://github.com/acme/marketplace.git
ziro plugin install acme:some-plugin
ziro plugin list
ziro plugin validate ./my-plugin --strict   # exit 1 on errors (and on warnings with --strict)

ziro agents list
ziro agents add my-agent --name "My Agent"
ziro agents set-model my-agent anthropic/claude-sonnet-5
ziro agents add-subagent my-scout --namespaces rag --skills deep-research
```

Agents resolve their config **most-specific-first** across three roots:
`<project>/.ziro/agents/<id>/` → `~/.ziro/agents/<id>/` → the bundled package. So
you can override or add agents for an installed ziro without touching the
package: drop files under `~/.ziro/agents/<id>/`.

## Documentation

- Full docs: **[docs.ziro-agent.com](https://docs.ziro-agent.com)**
- Architecture, subsystem internals, and development setup:
  [CONTRIBUTING.md](https://github.com/hRupanjan/ziro/blob/master/CONTRIBUTING.md)
- Source and issues: [github.com/hRupanjan/ziro](https://github.com/hRupanjan/ziro)
- What comes next: [ROADMAP.md](https://github.com/hRupanjan/ziro/blob/master/ROADMAP.md)
- Reporting a vulnerability: [SECURITY.md](https://github.com/hRupanjan/ziro/blob/master/SECURITY.md)

## License

MIT. See [LICENSE](https://github.com/hRupanjan/ziro/blob/master/LICENSE).

The bundled `docx`, `pdf`, `pptx`, `xlsx` and `brand-guidelines` skills come unmodified from
[anthropics/skills](https://github.com/anthropics/skills) and are licensed under Apache 2.0.
Each folder carries its own `LICENSE.txt`.
`doc-coauthoring` is also an unmodified copy from there; it has no licence file upstream, so the MIT
licence here does not cover it.
