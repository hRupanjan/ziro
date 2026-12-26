# Plugin panel remainder (F37) and plugin export (F38)

Status: draft for approval (2026-12-25).
Issues: [#203](https://github.com/hRupanjan/ziro/issues/203) (F37) and
[#204](https://github.com/hRupanjan/ziro/issues/204) (F38), both wave 15.
Builds on: F32 to F36 and the plugin parity work (all shipped).
Plans: [2026-12-25-f37-plugin-panel.md](../plans/2026-12-25-f37-plugin-panel.md),
[2026-12-25-f38-plugin-export.md](../plans/2026-12-25-f38-plugin-export.md).

One spec because both close the plugin track. The two parts share no code and
either can ship first. `ziro/` is `packages/ziro-core/src/ziro/`, `ziro_cli/` is
`packages/ziro-cli/src/ziro_cli/`.

## 1. Goal

- **F37:** everything `/plugins install|update|remove|retrust` does is also
  possible from the panel, starting from a list of what the registered
  marketplaces offer.
- **F38:** a user turns their own skills and subagents into a standard Claude Code
  plugin directory with one command.

### Requirements

1. An install from the panel shows the same grants, and records the same consent,
   as the command.
2. The panel stays responsive during clones, downloads and `npm ci`.
3. Leaving at any point before the final yes installs nothing and leaves no
   staged tree.
4. An exported agent never has more tools in another harness than in ziro.
5. Export says everything it changed or dropped, and writes nothing when it fails.

### Non-goals

- Adding or removing marketplaces from the panel (`/plugins marketplace`, F35).
- Ratings, versions history, screenshots, or a detail page for a listing.
- Exporting policies, flavours, MCP servers, hooks or main agents.
- Re-exporting an installed plugin: its tree already is in that layout.
- Pushing to git or to a marketplace. The output is a directory.

### Anti-goals

- A second consent path that drifts from the first and shows less.
- Typing `u` on the wrong row removes someone's stored plugin secrets.
- A marketplace description repaints the terminal or imitates a dialog.
- An exported read-only reviewer that can run `Bash` in Claude Code.
- A `.env` in a skill folder ends up in a published plugin.

## 2. What exists today

Checked at `45dd7e01`.

| Fact | Where |
|---|---|
| The panel lists discovered plugins with toggle, auto-update, info and configure. Keys in use: `e d space a enter c f escape` | `ziro_cli/tui/plugin_panel.py:53-65` |
| It has four buttons, because five overflowed the row | `plugin_panel.py:91-98` |
| Its trust column already shows "update pending trust", with no way to answer it there | `plugin_panel.py:144` |
| `installer` splits fetch from consent: `stage_listing`, `stage_from_arg`, `stage_update`, then `commit(staged, "install" / "safe_only" / "cancel")`; plus `next_dependency_stage`, `retrust(expected_hash=)`, `remove(keep_data=)`. None of them raises | `ziro/plugins/installer.py:784, 824, 1461, 892, 1242, 1579, 1866` |
| A source that runs a command returns `needs_approval` with the exact text, and only that text may be approved | `ziro_cli/commands/builtins.py:1656-1679` |
| Every staging has its own directory, so two surfaces cannot wipe each other's. A slash command still cancels its own waiting install first | `installer.py:592-621`; `_discard_pending_install`, `builtins.py:1762` |
| The waiting install is on the runner, shared by all slash commands | `ziro/runtime/runner.py:454` |
| `marketplace.list_plugins` may clone, and skips a broken marketplace silently | `ziro/plugins/marketplace.py:1866-1876` |
| `remove` deletes the plugin's data and stored options unless `keep_data` | `installer.py:1866` |
| `ziro_to_cc(name)` maps a ziro tool to its Claude Code name. It returns `None` for a built-in with no counterpart and for `ns:*` of a built-in namespace | `ziro/plugins/tool_map.py:177-203` |
| `opus`, `sonnet` and `haiku` already map to model tiers on import | `ziro/plugins/model_map.py:9-14` |
| `validate_plugin_dir` is read-only and never raises | `ziro/plugins/validate.py:256` |
| A subagent file declares `tools` and `namespaces`; both feed its tool list | `ziro/core/agent_profiles.py:427-455` |

### Corrections to the issues

- **#204** names `app/cli/plugin.py`. There is no `app` package; it is
  `packages/ziro-cli/src/ziro_cli/cli/plugin.py`.
- **#204** says ziro's own "agents/skills/commands". Ziro has no command file
  format of its own: prompt commands exist only inside plugins. So skills and
  subagents are exported.
- **#204** describes the input as the canonical `Plugin`. That model describes an
  installed tree. A user's skills and agents are loose files in the config layers,
  so the exporter reads those directly.
- **#203** writes `installer.stage()`. The functions are `stage_listing`,
  `stage_from_arg` and `stage_update`.
- **#203** does not mention answering "update pending trust". It belongs here: the
  panel shows the state and offers no action.

## 3. F37: the panel

### Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (recommended)** | A second view in the same panel, plus one flow object that calls the installer and asks through modals | One place for plugins. The flow is testable without a screen. |
| B | The panel submits `/plugins install x` and closes; the user confirms in the transcript | Almost no code, but the answer to a button is a typed command, which is what the issue wants to remove. |
| C | A separate marketplace screen | A second screen with its own keys and toggles for the same rows. |

### Layout and keys

- `Tab` switches between **Installed** and **Available**. The title shows the view
  and the count.
- **Available** has columns plugin, marketplace, description, and a filter line
  (`/` focuses it) matching name and description. Installed plugins are left out,
  judged by install id, not by name: two marketplaces may offer the same name.
- New keys: `i` install (Available); `u` update, `x` uninstall, `t` answer a
  pending trust (Installed). A key that does not apply shows a one-line reason.
- The button row keeps four buttons. In Available they are Install, Refresh,
  Installed, Close.
- While something runs, the detail line says what (`fetching docs-tools...`) and
  other install, update and remove keys are refused.

### Listing

- Loading runs in a worker thread, one marketplace at a time, and fills the table
  as each arrives. A marketplace that fails gets its own line with the reason.
- It uses the existing checkouts. `f` fetches them again.
- All listing text goes through `printable_ascii` and `escape`, and is cut to one
  line.

### The flow

`PluginFlow` (`ziro_cli/plugin_flow.py`) runs one operation:

1. Stage in a thread.
2. `needs_approval`: a modal shows the exact command. Yes stages again and
   approves only that text; there is no "safe parts only" here.
3. Consent modal: the staging notes (a downgrade, a rename), then
   `render_consent_manifest`, the same text as the command, with
   **Trust and install**, **Safe parts only** (only when there are dangerous
   grants) and **Cancel**. Cancel has the focus.
4. Commit in a thread. Then hot-load on the graph loop, then the options modal when
   options are missing.
5. The next dependency, if any, starts again at step 2 with its own consent.

- `Esc` in any modal, closing the panel, or quitting cancels the staged tree, also
  when the fetch is still running. A commit that has started is not interrupted.
- Update refreshes the plugin's marketplace first, as the command does. Retrust
  passes the hash of the tree that was shown.
- **Uninstall** asks first and names what goes: files, stored options and secrets.
  Choices: Remove, Remove but keep data, Cancel (focused).
- The marketplace policy is checked inside the installer. A refusal is shown as
  its message.

## 4. F38: export

### Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (recommended)** | A command that takes explicit skill and agent ids and writes a directory, then checks it with ziro's own importer and validator | Nothing leaves by accident. The importer is the proof that it is a plugin. |
| B | Export everything in the project's `.ziro` | One word shorter, and publishes private skills. |
| C | Build a canonical `Plugin` and write from that | `Plugin` stores parsed results and hashes of an installed tree. Filling it from loose files means faking most of it. |

### The command

```
ziro plugin package <name> [--skill ID]... [--agent ID]... [--out DIR]
                    [--version 0.1.0] [--description TEXT] [--author NAME]
```

- At least one `--skill` or `--agent`. The default output is `./<name>`.
- Ids resolve as at runtime, most specific layer first. A bundled skill or agent
  can be exported. One that comes from an installed plugin is refused.
- An output path that exists and is not an empty directory is refused.
- It prints each file, each note, and the result of the check. Exit 0 with notes,
  1 on an error.
- The tree is built in a temporary sibling directory, checked there, then renamed,
  so a failure leaves nothing.

### What is written

```
<name>/.claude-plugin/plugin.json   name, version, description, author
<name>/skills/<id>/...              the skill's folder
<name>/agents/<id>.md               the converted subagent
```

**Skills** are copied as they are. Links are not followed. Left out, each with a
note: every name that starts with a dot (ziro hides those at runtime too),
`__pycache__`, `node_modules` and the like (`SKIP_DIRS`), and, in any case,
`*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*` and
`secrets.enc`. A skill whose text names ziro tools
(`shell:run_shell`) gets a note, not a rewrite.

**Agents** are converted:

| Ziro | Claude Code |
|---|---|
| file id | `name` |
| `description` | `description`; missing is an error, since the model picks agents by it |
| `tools` and `namespaces` | `tools`, always written |
| `denylist` | removed from that list |
| tier token (`${PLANNING_MODEL}`, ...) | `opus`, `sonnet`, `haiku` |
| a concrete model id, or none | `inherit`, with a note |
| `hard_tool_round_budget` | `maxTurns` |
| `soul` | a first paragraph of the body |
| `skills`, `requires`, everything else | dropped with a note |

**Tools, and why the list is always there.** Claude Code gives an agent every tool
when `tools` is missing, and its documentation says so. So:

- each name goes through `ziro_to_cc`; one without a counterpart is dropped with a
  note;
- `ns:*` of a built-in namespace becomes the counterparts of that namespace's
  tools, never a wildcard;
- when nothing is left, the agent is an error. An empty list would not launch, and
  a missing one would grant everything;
- the tools that start subagents are dropped: Claude Code's `Agent` can start any
  agent type, with tools the exported agent does not have;
- with `permissionMode: plan` the write and shell tools are dropped as well, because
  Claude Code would ignore the mode;
- a tool of an MCP server keeps its name, with a note that the reader needs that
  server.

Claude Code ignores `hooks`, `mcpServers` and `permissionMode` in a plugin's
agents. A ziro permission rule therefore has no place to go: the note says that
the reader's own permission settings apply.

**The check.** The finished tree goes through `import_claude_code` and
`validate_plugin_dir`. An error, or a different set of skills and agents than was
asked for, fails the command.

## 5. Testing

- F37: the flow against a fake installer, every exit of every step; the panel with
  a Textual pilot; one test with the real installer and a local marketplace
  directory. Snapshots on Linux only.
- F38: golden conversions; every bundled subagent exported and checked; a property
  test that the exported tool list, mapped back, is never wider than the original.
- Manual, recorded in the F38 pull request: load one exported plugin in Claude
  Code with `--plugin-dir` and run its agent.

## 6. Decisions for the owner

| # | Question | Recommended default |
|---|---|---|
| 1 | Does opening Available fetch marketplaces? | No. Use what is on disk; `f` fetches. A marketplace never fetched before is cloned once |
| 2 | Does uninstall delete data by default? | Yes, like the command, with "keep data" as a visible choice |
| 3 | F38: pull it out of the backlog now? | Yes, after F37. It is about two days and touches no runtime code |
| 4 | F38: also write a `marketplace.json`? | No. The directory installs by path; add it when someone publishes several plugins |
| 5 | F38: licence of exported bundled content? | Write a note naming ziro as the source; leave `license` unset for the user to fill in |

## 7. Dependencies

None on open work. Both touch `ziro_cli/cli/plugin.py` or its neighbours, and F52
(modular install) may move optional parts of the CLI, so whichever is second
rebases. F55 changes one row of the tool map; export then gains
`schedule:schedule_wakeup` with no change of its own.

## 8. Left to the builder

- Exact column widths and modal styles, within the existing panel's look.
- Whether the filter also matches the marketplace name.
