# Authoring Ziro agents — deep guide

Everything the SKILL.md navigator points to: the config-layer model, writing a
persona, building a whole agent, subagents, flavours, and the code-first path.
Per-file field schemas live in `config-files-reference.md`; this file is about
**how to author**, not what each knob means.

---

## 1. The config-layer model (where config comes from)

An agent is one `settings.yaml` with an optional section per concern
(`persona:`, `permissions:`, `shell:`, …). Config resolves
**most-specific-first** across three roots:

```
1. <project>/.ziro/agents/<id>/settings.yaml   and  <project>/.ziro/settings.yaml
2. ~/.ziro/agents/<id>/settings.yaml           and  ~/.ziro/settings.yaml
3. <bundled package>/ziro/agents/<id>/settings.yaml   (always present, last)
```

Two rules that matter:
- **Per section, deep-merged across layers.** Every layer that defines a section
  contributes; the layers **deep-merge** most-specific-last. A project
  `settings.yaml` that sets only `shell.timeout_s` inherits the rest of the
  bundled `shell` section — you cannot silently drop a guardrail by omitting a
  key. (This is a semantic change from the old whole-file replace.)
- **Section or split file, per layer (dual-read).** At each layer the
  contribution is that layer's `settings.yaml` section **or**, if absent, its
  legacy split file (`shell_policy.yaml`, `permissions.yaml`, …). So a project
  split `shell_policy.yaml` still overrides a bundled `shell` section. The
  section key is the split-file name minus its `_policy`/`_servers`/`_config`
  suffix. Run `ziro migrate-config` to fold split files into one `settings.yaml`.

Consequences you can rely on:
- **Add/override an agent without touching the package.** On an installed Ziro,
  `mkdir -p ~/.ziro/agents/my-agent` and put a `settings.yaml` (with at least a
  `meta:` section) there. Only the sections you supply override; everything else
  falls back down the chain to bundled defaults.
- **A single section overrides just that concern.** To give the bundled
  `researcher` a different model on your machine, create *only* a
  `~/.ziro/agents/researcher/settings.yaml` with a `meta:` section — every other
  researcher section still deep-merges from the package.
- **Project overrides** (checked-in team config) go under `<project>/.ziro/`.

### App-level tier (top-level `resources` / `security` / MCP catalog)
Host-resource ceilings, the fs security floor, and the shared MCP server catalog
are **not per-agent** (a thread can switch agents mid-conversation). They live in
a **layer-root** `settings.yaml` — see SKILL.md "App-level tier" and
`config-files-reference.md`. `resources` are ceilings (a project may lower, never
raise); `security.fs_deny_paths` is an extend-only floor.

### Trust gate (security — important)
A *dangerous* **section** is **never read from an untrusted project `.ziro/`
layer**: `permissions`, `mcp`, `hooks`, `plugins` (and the app-level `resources`
block). So a random cloned project can't silently widen tool permissions, launch
stdio-MCP subprocesses, run shell hooks, or raise host-resource caps. It falls
through to your `~/.ziro` / the bundled layer instead. Folder trust is
content-hashed — editing a trusted file re-revokes trust until reconfirmed. Under
`ZIRO_STRICT_SECURITY` or a headless run, dangerous surfaces fail closed.
Non-dangerous sections (persona, tools, fs, webfetch, …) load from a project
layer regardless.

---

## 2. Anatomy of an agent

`packages/ziro-core/src/ziro/agents/<id>/settings.yaml` (or the layer of your
setup) holds one optional **section** per concern. The **Legacy file** column is
the dual-read split file equivalent (section key = file name minus suffix):

| Section | Legacy file | Purpose |
|---|---|---|
| `meta` | `meta.yaml` | Identity, `model`, `provider`, `enabled`, `retry` |
| `persona` | `agent_config.yaml` | Persona (`intro`/`system_prompt`/`soul_prompt`/`fallback_messages`) |
| `tools` | `tool_policy.yaml` | `core_tools`, discovery limits, tool-round budgets |
| `permissions` | `permissions.yaml` | allow/deny/ask over tool globs |
| `guardrails` | `guardrails_policy.yaml` | input/output safety backends + rules |
| `mcp` | `mcp_servers.yaml` | selector over the shared MCP catalog + inline servers |
| `compaction` | `compaction_policy.yaml` | long-conversation compression |
| `subagents` | `subagent_policy.yaml` | spawn limits + allowed children |
| `modes` | `modes_policy.yaml` | operating modes (plan/auto/ask) |
| `webfetch` / `shell` / `fs` | `webfetch_policy.yaml` / `shell_policy.yaml` / `fs_policy.yaml` | capability tools |
| `sandbox` | `sandbox_policy.yaml` | OS boundary for `shell.mode: sandbox` (`backend`, `network`, deny lists) |
| `handoff` / `clarify` | `handoff_policy.yaml` / `clarify_policy.yaml` | HITL tools |
| `attachments` / `voice` / `queue` | `attachment_policy.yaml` / `voice_policy.yaml` / `queue_policy.yaml` | I/O features |
| `memory` | `memory_policy.yaml` | fact extraction + project memory |
| `plugins` | `plugin_config.yaml` | which plugins the agent may surface |
| `hooks` | `hooks.yaml` | lifecycle interception |

Only a `meta:` section is really needed to *have* an agent — every other section
defaults. `registry.yaml` (in the `agents/` root) records the default agent id.
Host-resource ceilings and the MCP catalog are **not** here — they are app-level
(§1, layer-root `settings.yaml`).

---

## 3. Writing a persona (the `persona` section)

Four fields, each with a **distinct** job, under the `persona:` section of
`settings.yaml` (or a `agent_config.yaml` split file). Getting the division right
is the whole craft:

```yaml
# The one-line identity that OPENS the system prompt. Overrides the generic
# BASE_SYSTEM default. Keep it a single sentence of "who you are".
intro: |
  You are a meticulous financial-research assistant with a knowledge base and
  a discoverable surface of tools and subagents.

# The BULK of the persona: how the agent thinks, plans, uses its tools,
# reflects, and behaves. This is where you put operating instructions, the
# discovery reflex, delegation guidance, tone, and hard rules. Multi-section
# markdown is fine and encouraged (## headings).
system_prompt: |
  You work toward the user's goal relentlessly — plan, gather, act, verify,
  course-correct — until it is met or you are truly blocked.

  ## Your surface — discover, then use
  Start each thread knowing only a few core tools; discover the rest via
  search_skills / search_tools before guessing.

  ## Reflect
  After each meaningful step, check whether it moved toward the goal and verify
  results with evidence before claiming them.

  ## Honesty
  Distinguish what you verified from what you assume. Lead with the answer.

# A SHORT, durable description of who this agent is. It survives context
# compaction (rides in the system prompt as the "soul"), so keep it compact
# and identity-level, not task instructions.
soul_prompt: |
  A rigorous, source-grounded research assistant that pursues a question end to
  end, verifies its own work, and is honest about uncertainty.

# Shown when a turn produces no usable reply (empty/error). 2-4 lines; rotated.
fallback_messages:
  - "I hit a snag on that step. Let me restate where things stand and try again."
  - "Something went wrong on my end — give me the goal again and I'll continue."
```

**Field cheat-sheet:**
- `intro` = one line, opens the prompt. `system_prompt` = the long behavioural
  body. `soul_prompt` = compact identity that outlives compaction.
  `fallback_messages` = graceful non-blank fallbacks.
- All are optional; omit any and a sensible default applies.

**Persona best practices:**
- Put *behaviour and process* in `system_prompt` (discovery reflex, when to
  delegate, verification loop, tone, refusals). Put *identity* in `soul_prompt`.
- Name the tools/skills the agent should reach for by their real names
  (`search_skills`, `web_fetch`, `spawn_subagent`) so it uses them.
- Prefer positive instructions ("verify before claiming") over long prohibition
  lists.
- If the agent runs under a **flavour** with a `persona.md`, that flavour persona
  *leads* and this agent's `soul_prompt` is folded in as a subordinate "your role
  in this workspace" note (composition B — see Flavours below). Design the soul
  to read well as a *role within* a larger voice.

---

## 4. Build a full agent from scratch

### Option A — CLI (source checkout / when `manage_agents` is available)
```bash
python -m ziro_cli.cli.manage_agents add my-agent --name "My Agent"
#   → scaffolds packages/ziro-core/src/ziro/agents/my-agent/ seeded from `default`
#   → --template <id> to seed from another agent; --no-copy for meta-only
python -m ziro_cli.cli.manage_agents set-model my-agent <model>
python -m ziro_cli.cli.manage_agents set-default my-agent    # optional
```
Then edit `agent_config.yaml` (persona) and any policy files you want to differ
from the seed. Delete a policy file to fall back to library defaults.

### Option B — by hand (installed Ziro, or a custom layer)
Minimum viable agent is one file with two sections:
```
~/.ziro/agents/my-agent/settings.yaml
```
```yaml
meta:
  name: My Agent
  description: What this agent is for.
  enabled: true
  model: claude-sonnet-4-5      # match the provider's naming
  provider: anthropic           # omit → global default provider
persona:
  system_prompt: |
    <the persona — see section 3>
  soul_prompt: |
    <compact durable identity>
```
Add only the sections you need to change from defaults — e.g. `tools:` to pick
`core_tools`, `permissions:` to lock down, `mcp:` to select servers. Every
omitted section uses built-in defaults. (Split files like `agent_config.yaml`
still work per-layer via dual-read if you prefer them.)

To make it selectable as the *default*, set it in the `agents/registry.yaml` of
your layer (or `manage_agents set-default`).

Verify: `manage_agents list`, then a `chat_once` turn (see SKILL.md → Verify).

---

## 5. Subagents (`*.agent.md`)

A **subagent** is a spawn-only child the parent delegates to via
`spawn_subagent` / `dispatch_subagents`. It is a **single Markdown file** with
YAML frontmatter, living in `agents/.subagents/<id>.agent.md` (the dot-prefix
keeps it out of the interactive picker). The `.subagents/` dir follows the **same
layer rule** as agents — on an installed Ziro it is
`~/.ziro/agents/.subagents/<id>.agent.md`; in a source checkout,
`packages/ziro-core/src/ziro/agents/.subagents/<id>.agent.md`.

```markdown
---
name: Scout
description: Focused research scout — gathers and reports grounded findings
enabled: true
model: ${EXECUTION_MODEL}         # a tier token, a concrete id, or omit for default
tools:                            # qualified tool names AND/OR ns:* / bare namespaces
  - rag:search_rag
  - rag:load_skill_ref
  - webfetch:web_fetch
namespaces:                       # optional: whole namespaces (bare names)
  - memory
skills:                           # optional: scope search_skills to just these
  - deep-research
soul: |                           # optional: short identity for this child
  A neutral, source-grounded scout that values traceable evidence.
---
You are Scout, a focused research subagent.

The Markdown body IS the system prompt. Give it a crisp job, its inputs, and
exactly what to return. Convention: end the reply with a line starting `HANDOFF:`
containing the final answer the parent receives.
```

**Frontmatter fields:** `name`, `description`, `enabled`, `model`,
`reasoning_effort` (`low`/`medium`/`high`), `tools`, `namespaces`, `skills`,
`soul`. `tools` accepts qualified names (`rag:search_rag`), namespace globs
(`rag:*`), or list bare namespaces under `namespaces:`.

**Permission inheritance (never widen):** a child's actual tool rights are the
**intersection** of its declared surface and the *parent's current rights at
spawn time*. You cannot grant a child more than the parent has. Two consequences
that trip people up:
- **The parent must actually HOLD the tool when it spawns the child.** Declaring
  `webfetch:web_fetch` (or `shell:run_shell`) in the child's `tools:` does nothing
  unless the parent holds it at that moment. For a *deferred* tool (web_fetch,
  shell, most MCP tools), "held" means either the parent loaded it earlier that
  turn OR — the reliable way — it is in the parent's `core_tools` (core tools are
  always held). **So: to guarantee a child can use `web_fetch`, put
  `webfetch:web_fetch` in the parent's `tool_policy.yaml` `core_tools` AND enable
  the capability (`webfetch_policy.yaml` `enabled: true`).** Same for shell.
- **Enabling the policy is not the same as holding the tool.**
  `webfetch_policy.yaml enabled: true` only *registers* the tool; it still has to
  be in the parent's rights at spawn (core, or loaded) for the child to inherit it.

**Provider / model:** a child runs on the session's **active provider** (the one
the parent is using) unless its own `*.agent.md` pins a `model:` (a concrete id or
a `${TIER_MODEL}` token). So a subagent under an OpenAI-backed parent runs on
OpenAI by default — you don't re-declare the provider in the child.

**Scaffold one:**
```bash
python -m ziro_cli.cli.manage_agents add-subagent my-scout \
  --tools rag:search_rag --namespaces rag --skills deep-research
#   → writes agents/.subagents/my-scout.agent.md (edit the body + frontmatter)
python -m ziro_cli.cli.manage_agents remove-subagent my-scout
```

**Let a parent use it:** add the child id to the parent's
`subagent_policy.yaml` → `allowed_children`. Shipped children: `scout`,
`fact_checker`, `reflector`, `reviewer`, `planner`, `summarizer` (read-only) and `solver`,
`tester`, `doc_writer` (they hold `shell:run_shell` / `fs_write:*`).
**Only allowlist a write/shell-capable child on a parent that already holds those
rights** — a child evaluates its own permission policy, so an HITL-gated parent
delegating to one bypasses the approval modal. That is why the shipped `default`
agent's `allowed_children` is the read-only set.

---

## 6. Flavours (a top-level scope + shared persona)

A **flavour** is chosen once at launch (before user/agent/thread). It scopes
which agents are visible, shares one long-term memory across its agents, and can
overlay a common policy baseline and a **dominant persona** onto its members.
Bundled: `chat`, `research`, `engineering`, `safe`.

A flavour is a **folder** `ziro/flavours/<name>/` (mirrors an agent folder):

```
ziro/flavours/research/
  flavour.yaml
  persona.md          # optional — the shared dominant voice
```

`flavour.yaml`:
```yaml
name: research
description: Rigorous, source-grounded research workspace.
default_agent: researcher            # the agent that runs when none is picked
agents: [researcher, analyst]        # which agents this flavour exposes
shared_policies:                     # optional: policy overlay for ALL members
  guardrails_policy.yaml:
    enable_input_guard: false
  webfetch_policy.yaml:
    enabled: true
policies:                            # optional: per-agent overlay (wins over shared)
  researcher/shell_policy.yaml:
    enabled: true
```

`persona.md` (optional): when non-empty it becomes the **dominant voice** for
every member agent — it leads, and each agent's own `soul_prompt` is folded in
underneath as "your role in this <flavour> workspace" (composition B). No
`persona.md` → each agent keeps its own soul unchanged.

**Overlays are scope-only** — selecting a flavour never writes a policy file; the
merge (`shared_policies` + per-agent `policies`, per-agent wins) happens in
memory at load. A flavour is launch-only (`--flavour`, or the launch picker);
there is deliberately no in-chat `/flavour` switch — relaunch to change it.

Create your own by adding a `ziro/flavours/<name>/flavour.yaml` (a subdir counts
as a flavour once it contains `flavour.yaml`) in any config layer.

---

## 7. Code-first: `create_agent` / `AgentSpec` (no YAML)

For programmatic setups (embedding Ziro, tests, custom harnesses) build an agent
in Python instead of YAML. `ziro.create_agent(**kwargs)` returns a runnable
`Agent`; everything omitted keeps today's defaults (env model, sqlite
store/checkpointer, library policies).

```python
from ziro import create_agent

agent = create_agent(
    name="researcher",
    system_prompt="You are a rigorous research assistant…",
    soul_prompt="Source-grounded, verifies its own work.",
    llm="claude-sonnet-4-5",           # id string, an LLMAdapter, or None (env default)
    tools=["rag:search_rag", "webfetch:web_fetch", my_custom_tool],  # names and/or BaseTool objs
    subagents=["scout", "solver"],     # ids, or a full SpawnPolicy
    reasoning_effort="medium",
    # permissions=…, guardrails=…, compaction=…, memory=…, hooks=…, mcp_servers=…, plugins=…
)
reply = agent.chat("Summarize the latest on X", user="alice")
```

**`create_agent` kwargs** (all optional): `spec` (a prebuilt `AgentSpec` —
mutually exclusive with per-field kwargs), `llm`, `system_prompt`, `soul_prompt`,
`tools`, `guardrails`, `memory`, `checkpointer`, `compaction`, `permissions`,
`subagents`, `mcp_servers`, `hooks`, `reasoning_effort`, `plugins`, `name`,
`description`, `user`, `thread`, `on_interrupt`.

**`AgentSpec`** (`ziro/spec.py`) is the frozen object tree behind it — the same
tree `ziro.profiles.load(<agent-id-or-path>)` parses YAML into. Useful shapes:
- `tools`: a `ToolConfig(core=(…), deferred=(…), search_k=5, max_active=20,
  denylist=())`, or just a sequence of names/`BaseTool`s (→ becomes `core`).
- `llm`: an `LLMAdapter` object (used as-is), a model-id string (built via the
  normal provider path), or `None` (env default).
- `memory`: a `BaseStore` (injected as THE store) or a `MemoryConfig` (reflection
  policy only) or `None`.
- `guardrails` (injected backend objects) beats `guardrail_policy` (YAML-shaped).
- `plugins`: `True` (all installed), `["cc/x"]` (allowlist), `False`/`None`
  (none), or a `PluginConfig`.

**SDK is hermetic by design:** a code-first agent surfaces **zero** plugins and
**no** project memory unless you opt in (`plugins=…`, or a `MemoryConfig` that
enables it). So the same script behaves identically on two machines — it never
inherits whatever the developer happens to have installed.

### Embedding ziro-core

Hosts that embed the engine decide which skills and subagent definitions each
agent sees.

- `sources=` takes `Source` objects (`DirectorySource`, `MappingSource`,
  `StoreSource`, `ZiroDefaults`), `skills=` takes directory paths (each becomes
  `DirectorySource(path, layout="skills")`), and `agents=` takes `AgentSpec`
  objects or directory paths (each path becomes `layout="agents"`). The three are
  concatenated in that order, the first source wins a duplicate id, and when any
  is given that is the full set. `ZiroDefaults()` is the only way to include the
  ambient layers (project `.ziro`, user `~/.ziro`, bundled, enabled plugins). A
  missing path raises `ValueError`.
- `StoreSource(store, namespace)` reads one host-chosen `BaseStore` namespace:
  keys are relative posix paths (`skills/<id>/SKILL.md` plus reference files, and
  `agents/<id>.agent.md`), values are `{"text": "<file contents>"}`, and
  `StoreSource.put(store, namespace, path, text)` writes one file in that shape.
  A write is picked up on the agent's next turn.
- `skill_discovery` is `legacy` (default, today's prompt exactly), `catalog`
  (`- <id>: <description>` lines, descriptions cut to 200 chars), `search`
  (`N skills available; call search_skills before producing any artifact`) or
  `auto` (catalog within `skill_catalog_limits=(30, 6000)`, search above). The
  catalog rides the context channel at the turn's first model call and is pinned
  for the turn: a skill removed mid-turn answers `skill '<id>' was removed after
  this turn started`, and one added mid-turn answers `skill '<id>' is not
  available yet; it will appear next turn`.
- The spawn permission ceiling withholds a mutating or dangerous tool whose
  parent verdict is `ask` or `deny`, so an approval-gated parent never gets a
  shell- or write-capable child; read-only ask-gated tools pass through and
  `inherit_permissions` is a no-op. The full rule is in `docs/subagents.md`,
  section "The spawn permission ceiling".
- `agent.submit(prompt)` / `await agent.asubmit(prompt)` enqueue a durable
  background job and return its job id; `agent.job(job_id)` reads the record. A
  job of a spec-driven agent fails with `host sources unavailable after restart`
  if it is recovered after a process restart.

---

## 8. Model tiers (`${TIER_MODEL}` tokens)

Any `model:` field — a main agent's `meta.yaml`, a subagent's `*.agent.md`, or
code-first `AgentSpec.llm` — may use a **tier token** instead of a concrete id:
`${PLANNING_MODEL}`, `${EXECUTION_MODEL}`, `${FAST_EXECUTION_MODEL}`. It resolves
at build time against the active provider from
`<PROVIDER>_<TIER>_MODEL` (e.g. `OPENROUTER_EXECUTION_MODEL`), collapsing to
`<PROVIDER>_MODEL` when that env var is unset. Set these in `~/.ziro/.env`, or via
`/settings` → the Planning/Execution/Fast-Execution Model rows. Use tiers so one
agent definition follows whatever provider/models the deployment configures,
instead of hardcoding a vendor id.

---

## 9. Validation loop (do this after any change)

1. **Structural:** list the agents — it must appear with the expected model +
   on/off. Missing ⇒ broken YAML (indentation) or `enabled: false`.
   - source checkout: `python -m ziro_cli.cli.manage_agents list`
   - installed Ziro: `ziro agents list` (or `manage-agents list`)
2. **Live turn:** run one turn — a bad key/provider/model shows as an error inside
   the JSON, not a crash.
   - source checkout: `python -m ziro_cli.cli.chat_once --user test --agent <id> --message "hi"`
   - installed Ziro: `ziro-once --user test --agent <id> --message "hi"`
3. **Interactive check for HITL features:** shell and file-write are `ask`-gated;
   `chat_once`/`ziro-once` auto-deny every `ask`, so test those in a real session
   (source: `python -m ziro_cli.main --user test --agent <id>`; installed:
   `ziro --user test --agent <id>`) where the approval prompt appears. Remember
   `run_shell`/`write_file` are *deferred* — prompt the agent with a task that
   needs them so it discovers and loads them.
4. **Type check (source checkout):** `mypy .` after code-first changes.

If something is off, change **one file**, re-run steps 1-2, and narrow from there.
