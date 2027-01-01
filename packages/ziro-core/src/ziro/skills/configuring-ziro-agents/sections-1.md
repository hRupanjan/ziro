# Section reference, part 1: identity, tools, rights, helpers

`sections-2.md` has guardrails, memory, compaction, web, voice, the other small sections, and the files that
belong to a layer. Every section is optional. "Default" is what applies when no layer sets the key. A bundled
agent may set something else in its own file. The name in brackets is the old split file and the key used in
`flavour.yaml` policies.

## `meta` (meta.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | `null` | Shown name. Unset: the folder name |
| `description` | `""` | One line in the agent list |
| `enabled` | `true` | `false` hides the agent |
| `provider` | `null` | Provider id. Unset: the default provider |
| `model` | `null` | Model id or tier such as `${PLANNING_MODEL}` |
| `reasoning_effort` | `null` | `high`, `medium`, `low`, `xhigh`, `max`, `"off"` |
| `retry` | `null` | See below |

`meta.retry`: `enabled` (`true`), `max_attempts` (`3`), `base_delay` (`1.0`), `max_delay` (`20.0`), `max_elapsed`
(`60.0` seconds in total, or `null`), `exponential_jitter` (`true`).

## `persona` (agent_config.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `intro` | `""` | First line of the system prompt |
| `soul_prompt` | `""` | Character and tone |
| `system_prompt` | `""` | Instructions |
| `fallback_messages` | `null` | Reply, or list of replies, when the model returns nothing |

## `tools` (tool_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `core_tools` | `[]` | Tools offered every turn: `ns:tool`, `ns` or `ns:*` |
| `denylist` | `[]` | Full names that the tool search never offers |
| `search_k` | `5` | Results of one tool search |
| `max_active` | `20` | Tools loaded at once, the oldest goes first |
| `recursion_limit` | `null` | Steps in one turn, about two per tool round. Unset: 80 |
| `soft_tool_round_budget` | `null` | After this many rounds the agent is told to finish |
| `hard_tool_round_budget` | `null` | After this many rounds it can call no more tools |

## `permissions` (permissions.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | `false` allows everything |
| `default_action` | `allow` | `allow`, `ask` or `deny` when nothing matches |
| `allow`, `ask`, `deny` | `[]` | Tool name patterns |
| `dangerous_default_deny` | `["shell:*"]` | Refused unless `allow` names it |
| `mcp_default_ask` | `true` | Ask for MCP tools that no rule names |
| `commands` | off | Rules per shell command, see below |
| `remember_default_scope` | `thread` | `once`, `thread` or `always` |
| `version` | `"1"` | Leave as it is |

`permissions.commands`: `enabled` (`false`), `rules` (list of `match` and `action`), `no_sandbox` (`ask_once`), and
`categories` with `read`, `write`, `delete`, `install`, `network`, `secrets`, `system`, `outside`, `other`. Meaning and
defaults are in `permissions.md`.

## `shell` (shell_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Adds the shell tools |
| `mode` | `host` | `sandbox` runs everything in the sandbox or refuses |
| `confine` | `false` | Keep the working folder inside the project |
| `workdir` | `null` | Working folder. Unset: the project |
| `allow`, `deny` | `[]` | Regular expressions on the command line. `deny` adds to a built-in list |
| `timeout_s` | `120.0` | Then the command moves to the background or is stopped |
| `max_output_bytes` | `16000` | Output kept per call |
| `env_passthrough` | a short list | Variables that commands see (`PATH`, `HOME`, `TEMP` and the like) |
| `secrets` | `[]` | Secret names that every command gets |
| `interpreter` | `bash` | `host` uses the system shell |
| `bash_path` | `null` | Where bash is, if it is not found |
| `session` | `oneshot` | `persistent` keeps folder and variables |
| `background` | `auto` | `always` or `never` overrides the model's choice |
| `max_background` | `4` | Background commands per chat |
| `persist_background` | `false` | They survive a restart |
| `bg_shell_ttl_hours` | `24` | Then they are cleaned up |
| `sandbox_launcher` | `null` | Command for `sandbox.backend: template`, with `{workdir}`, `{cwd}`, `{scratch}`, `{image}` |
| `sandbox_image` | `""` | Value for `{image}` |
| `use_shell`, `shell_executable` | `true`, `null` | Only with `interpreter: host` |

## `sandbox` (sandbox_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `backend` | `null` | `srt` or `template`. Unset: `template` if a launcher is set, else `srt` |
| `network` | `"off"` | `off`, `allowlist` or `on` (`srt` refuses `on`) |
| `allowed_domains` | `[]` | Hosts for `allowlist` |
| `deny_read` | `[]` | More paths that cannot be read |
| `deny_write` | `[]` | More paths that cannot be written. Patterns work on macOS only |
| `extra_write_roots` | `[]` | Absolute folders outside the project that may be written |

## `fs` (fs_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Adds the file tools |
| `allow_write` | `true` | Adds `write_file` and `edit_file` |
| `confine` | `true` | Only paths inside the project |
| `deny_paths` | the built-in floor | Added to the floor, which stays |
| `respect_gitignore` | `true` | Ignored files are listed but not read |
| `ignore_dirs` | `.git`, `node_modules` and the like | Skipped when searching |
| `max_read_bytes`, `max_read_lines` | `256000`, `2000` | Per read |
| `max_write_bytes` | `512000` | Per write |
| `max_grep_matches`, `max_glob_results` | `200`, `200` | Per search |
| `scratch_enabled` | `true` | The chat's temporary folder (`tmp://`) |
| `ttl_days`, `clear_on_resume`, `max_scratch_bytes` | `7`, `false`, `268435456` | Cleaning and size of that folder |

## `modes` (modes_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Turns modes on |
| `modes` | `[]` | The modes, see below |
| `default` | `""` | Mode at the start. Unset: the first |
| `mutating_globs` | `["fs_write:*", "shell:*"]` | What `readonly` blocks and `confirm` asks for |
| `version` | `"1"` | Leave as it is |

Each mode: `name`, `label` (badge text), `preset` (`passthrough`, `readonly`, `confirm`, `accept_edits`, `auto`), extra
`allow`, `ask` and `deny` patterns, `note` (text for the model), `badge_color` (`steel`, `amber`, `red`, `muted`), and for
a planning mode `plan_gate: true` with `exec_mode`, the mode after the plan was approved.

## `subagents` (subagent_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Adds the tools that start helpers |
| `allowed_children` | `[]` | Who may be started. Empty: everyone enabled |
| `denylist` | `[]` | Who may not |
| `max_depth` | `1` | `1`: a helper starts no helpers of its own |
| `max_spawns_per_thread` | `8` | Per chat |
| `enable_parallel`, `max_parallel` | `false`, `3` | Several at the same time |
| `max_background` | `4` | In the background at the same time |
| `background` | `auto` | `always` or `never` overrides the model's choice |
| `timeout_s` | `300.0` | How long the parent waits |
| `max_child_requests` | `50` | Model calls of one helper |
| `child_recursion_count_default` | `25` | Steps of one helper |
| `notify_on_completion` | `true` | Say when a background helper is done |
| `auto_reinvoke` | `false` | Then start a turn by itself (costs tokens) |
| `transcript_max_chars` | `20000` | Length of a transcript that is read back |
| `model_defaults` | `{}` | `<subagent or default>: <provider>:` with `model` (list) and `reasoning_effort` |
| `routing` | see right | `enabled` (`true`), `allowed_providers`, `allowed_tiers`: what the parent may choose. Empty: all |
| `inherit_permissions` | `true` | No effect. The parent's ceiling always applies |

## `mcp` (mcp_servers.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enable` | `null` | Patterns of catalog servers to use. Unset: none |
| `deny` | `[]` | Patterns to leave out |
| `servers` | `{}` | Servers only for this agent |

Server keys: `transport`, `command`, `args`, `env`, `secrets`, `inherit_env`, `url`, `headers`, `auth`, `enabled`, `timeout_s`,
`allowlist`. Keys of `auth`: `type: oauth`, `client_id`, `client_secret` (may be `${NAME}`, never the value), `scopes`,
`flow` (`auto`, `authorization_code`, `device_code`), `discovery_url`, `authorization_url`, `token_url`,
`device_authorization_url`, `redirect_port`. Examples are in `models-and-mcp.md`.

## `hooks` (hooks.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | `false` turns all hooks of the agent off |
| `hooks` | `[]` | The hooks, see below |
| `max_context_chars_per_hook` | `10000` | Longer output goes to a file |
| `version` | `"1"` | Leave as it is |

Each hook: `name`, `event`, `enabled`, `matcher` (`"*"`), `python` or `shell`, `timeout_s` (`10.0`, for `shell`), `on_error`
(`allow`), `env`, `cwd`, `interpolate` (`true`), `use_bash` (`false`), `stdin` (`ziro` or `claude_code`), `parallel` (`false`).
Ziro sets `plugin_id` itself. Events are in `hooks-and-plugins.md`.

## `plugins` (plugin_config.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `null` | `false`: no plugins |
| `allow`, `deny` | `[]` | Patterns of plugin ids. `deny` wins |
| `agent_shell` | `[]` | Trusted plugins whose agents may use the shell |
| `monitor_wake` | `false` | A plugin monitor may start a turn |
| `preapproved_marketplaces` | `[]` | Marketplace addresses that are known. Installing still asks |
