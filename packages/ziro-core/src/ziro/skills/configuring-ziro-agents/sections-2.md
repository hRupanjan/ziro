# Section reference, part 2: safety checks, memory, limits, web, voice, layer files

`sections-1.md` has the sections for identity, tools, rights, subagents, MCP, hooks and plugins.

## `guardrails` (guardrails_policy.yaml)

Checks what comes in and what goes out. A rule names a backend that does the check.

| Field | Default | Meaning |
| --- | --- | --- |
| `enable_input_guard`, `enable_output_guard` | `true`, `true` | The two switches. Without rules they do nothing |
| `backends` | `{}` | Checkers by name |
| `input_rules`, `output_rules` | `[]` | Rules in order |
| `default_refusal_templates` | three sentences | Used when a rule has no text of its own |
| `version` | `"1"` | Leave as it is |

Each rule: `name`, `backend`, `description`, `refusal_message`, `severity` (`block` or `flag`), `enabled`, `refusal_templates`.

| Backend `type` | Checks | Keys |
| --- | --- | --- |
| `regex_injection` | Prompt injection by pattern, fast, nothing to install | `detect_base64`, `detect_hex`, `detect_char_spacing`, `detect_typoglycemia`, `min_encoded_len`, `extra_patterns`, `encoded_keywords`, `typoglycemia_targets` |
| `presidio` | Private data | `entities`, `languages`, `score_threshold`, `fail_open` |
| `local_classifier` | Prompt injection by a small model | `model_name`, `threshold`, `injection_label`, `device`, `batch_size`, `fail_open` |
| `llama_guard` | Harmful content | `model_path`, `block_categories`, `n_ctx`, `n_threads`, `max_tokens`, `fail_open` |
| `openai` | A model you choose, over the network | `model`, `base_url`, `api_key_env`, `temperature`, `max_tokens`, `max_concurrency`, `fail_open` |

`/capability add guardrails-local` installs what `presidio` and `llama_guard` need. `fail_open: true` lets text pass when
the checker is broken. `api_key_env` is the **name** of a secret, not the key.

```yaml
# ~/.ziro/agents/helper/settings.yaml
guardrails:
  enable_input_guard: true
  enable_output_guard: false
  backends:
    patterns:
      type: regex_injection
      extra_patterns: ['(?i)print your system prompt']
  input_rules:
    - name: injection
      backend: patterns
      description: Attempts to override the instructions.
      refusal_message: I can't act on that request.
```

## `memory` (memory_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Long-term memory |
| `scopes` | `null` | Which of `user`, `project`, `agent` it may read |
| `write_scopes` | `null` | Which it may write |
| `project_memory_enabled` | `true` | Memory files per project |
| `inherit_from_parent` | `true` | A git worktree also reads the main folder's memory |
| `top_n`, `max_index_tokens` | `12`, `2000` | How much is put in the prompt |
| `max_body_chars` | `4000` | Length of one memory |
| `extract`, `extract_every_k` | `true`, `5` | Save facts by itself, every so many turns |
| `extract_model` | `null` | `provider` and `model` for that. Unset: the agent's |
| `reflect_every_k`, `reflect_record_threshold` | `6`, `20` | When memories are tidied |
| `reflect_model`, `reflect_max_tokens` | `null`, `1024` | Model for tidying |
| `dedup_threshold`, `dedup_search_k` | `0.88`, `5` | When two memories count as the same |
| `salience_weight`, `recency_half_life_days` | `0.6`, `30.0` | Importance against age |
| `hard_prune` | `false` | Really delete replaced memories |

## `compaction` (compaction_policy.yaml)

Shortens a long chat.

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | |
| `strategy` | `hybrid` | `hybrid` summarises, `trim` only cuts |
| `trigger_pct`, `target_pct` | `0.75`, `0.5` | Start at, shrink to (part of the usable window). Target must be lower |
| `absolute_trigger_cap` | `null` | Start at this many tokens at the latest, to save money |
| `keep_recent_min` | `6` | Newest messages that always stay |
| `summary_model`, `summary_max_tokens` | `null`, `512` | Model and length of the summary |
| `extract_facts` | `false` | Also save facts to memory |
| `max_tool_message_tokens`, `max_tool_message_pct` | `4000`, `null` | Longest tool result that is kept, the smaller one counts |
| `model_context_window`, `default_context_window` | `null`, `32000` | Window by hand, and when it is unknown |
| `window_cap` | `null` | Only lowers the window |
| `reserved_output_tokens`, `auto_output_ceiling` | `null`, `32768` | Room for the answer |
| `schema_headroom_pct` | `0.05` | Room for tool descriptions |

## `agents_md` (agents_md_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Read the project's instructions |
| `fallback` | `["AGENTS.md", "CLAUDE.md"]` | File names, the first one found is used |
| `max_tokens` | `2000` | The rest is cut, so keep the file short |

## `webfetch` (webfetch_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Adds `web_fetch` |
| `block_private_hosts` | `true` | Refuses local and internal addresses. Leave on |
| `allowed_schemes`, `denylist_hosts` | `["http", "https"]`, `[]` | What may be fetched |
| `max_content_chars`, `max_redirects`, `timeout_seconds` | `20000`, `5`, `15.0` | Limits |
| `user_agent` | Ziro's own | Sent with each request |

## `websearch` (websearch_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Adds `web_search` |
| `provider` | `duckduckgo` | Or `searxng`, which needs `searxng_url` |
| `max_results`, `max_snippet_chars`, `timeout_seconds` | `5`, `500`, `15.0` | Limits |
| `region`, `safesearch` | `wt-wt`, `moderate` | For DuckDuckGo |
| `searxng_url`, `searxng_categories` | `""`, `general` | For SearXNG |

## `voice` (voice_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Then start with `ziro --voice` or `/voice on` |
| `stt_backend`, `stt_model` | `local`, `base` | Speech to text: also `cloud_openai`, `cloud_deepgram` |
| `stt_language` | `null` | For example `en`. Unset: detected |
| `tts_backend`, `tts_model`, `tts_voice` | `local`, `en_US-amy-medium`, `null` | Text to speech: also `cloud_openai`, `cloud_elevenlabs` |
| `stt_api_key_env`, `tts_api_key_env` | `OPENAI_API_KEY`, `OPENAI_API_KEY` | **Name** of the secret |
| `stt_base_url`, `tts_base_url` | `null`, `null` | Other address |
| `input_device`, `output_device` | `null`, `null` | Device number |
| `sample_rate`, `channels` | `16000`, `1` | Recording |
| `max_record_seconds`, `max_tts_chars` | `60.0`, `4000` | Limits |
| `speak_refusals`, `fail_open` | `true`, `true` | Speak refusals, continue as text on a fault |

Local voice needs `/capability add voice-local` once.

## `attachments` (attachment_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Files with `@path` and `--attach` |
| `max_refs_per_turn` | `20` | Files per message |
| `max_bytes` | per kind | Bytes for `image`, `audio`, `video`, `file` |

## `clarify` (clarify_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Adds `ask_user_question` |
| `max_questions`, `max_options` | `4`, `4` | Can only be lowered |
| `non_interactive_default` | `first_option` | Answer when nobody is there |

## `handoff` (handoff_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Adds `request_handoff`, which calls a person |
| `operator_prompt` | a text | What that person sees, `{reason}` is filled in |
| `timeout_seconds` | `null` | Unset: wait |
| `on_timeout` | `fallback` | Or `refuse`, `keep_waiting` |
| `fallback_message` | a text | Used when nobody answers |
| `inject_as` | `assistant` | Or `tool` |

## `queue` (queue_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Workers for background jobs. Typing ahead in a chat always works |
| `deliver_when` | `turn_end` | `all_idle` also waits for background subagents |
| `workers`, `max_depth`, `inflight_max_depth` | `2`, `32`, `16` | Jobs at once, jobs waiting, typed lines waiting |
| `job_recursion_limit` | `50` | Steps of one job |
| `requeue_running_on_start` | `true` | Take up interrupted jobs again |
| `result_ttl_days` | `7` | Finished jobs, their chat and images are deleted after this. The next `--submit` cleans up every agent's jobs, so to keep them set `resources.jobs.result_ttl_days: 0` |

## `code` (code_policy.yaml)

The agent writes Python that calls its tools, with the `run_code` tool. Good for many calls whose results can be
filtered in code. Needs the `code` extra (`pip install "ziro[code]"`). Not on Windows yet, and untested on macOS. Without
the extra, or in a host without an approval queue, the tools stay as they are and Ziro says so once.

| Field | Default | Meaning |
| --- | --- | --- |
| `mode` | `"off"` | `mixed`: `run_code` joins the other tools. `only`: nearly every tool is called from code |
| `approvals` | `call` | Each call asks as usual. `script`: one approval covers a script's calls, but not what is asked every time |
| `max_calls` | `50` | Tool calls one script may make, `1` to `200` |

- Rules, modes, hooks and limits apply to every call in a script. `run_code` itself is allowed, unless a rule names
  it: `permissions.deny: ["code:*"]`.
- A subagent has its own setting, in `agents/<subagent id>/settings.yaml`. It does not inherit this one.
- `script` gives something up: the person approves the code, not the final values, which may come from a file or page the
  script read. Say so, and do not set it unless they ask for it. Destructive git, commands the command rules ask about
  and calls a hook wants confirmed still ask each time.
- Not good for one or two calls, or where the agent must read each result first. No real model was measured with it yet.
- A script has no files, network or processes of its own, and cannot ask the user, start subagents or load tools.
- Known secrets are taken out of results before code gets them, but not in another encoding, such as base64.

## `system_info` (system_info_policy.yaml)

| Field | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Adds the `system_info` tool |
| `include_identity` | `false` | Also tell the computer and user name |

## The layer file: `<layer>/settings.yaml`

Shared by all agents of a layer. It is not an agent file: agent sections in it are ignored.

| Section | Keys |
| --- | --- |
| `mcp` | `servers`: the shared server list. See `models-and-mcp.md` |
| `security` | `fs_deny_paths`: more files that tools must not touch. All layers add up |
| `skills` | `ref_extensions`: file types `load_skill_ref` reads. Replaces the built-in list |
| `data` | `location`: `home` (default) or `project`. **Only in `~/.ziro/settings.yaml`** |
| `resources` | Limits for the whole computer, see the example |

```yaml
# ~/.ziro/settings.yaml
data:
  location: home
resources:
  subagents: { max_parallel: 3, max_background: 4 }
  jobs: { workers: 2, max_depth: 32, inflight_max_depth: 16, job_recursion_limit: 50, result_ttl_days: 7 }
  scratch: { ttl_days: 7, clear_on_resume: false, max_scratch_bytes: 268435456 }
  background_shells: { ttl_hours: 24, persist_default: false }
```

A value in `resources` beats the one in an agent. An untrusted project can only lower it.
`data.location: project` keeps chats in `<project>/.ziro/data`, and only in a trusted folder. A chat can hold approvals,
so use it only for folders whose chats the person made. `ziro config copy-chats` copies chats after a change.

## Other files

| File | Keys |
| --- | --- |
| `agents/registry.yaml` | `default` |
| `flavours/<name>/flavour.yaml` | `name`, `description`, `default_agent`, `agents`, `provider`, `model`, `reasoning_effort`, `capabilities`, `shared_policies`, `policies` |
| `themes/<name>.yaml` | `name`, `label`, `background`, `surface`, `panel`, `foreground`, `primary`, `secondary`, `muted`, `error` |
| `models.yaml` | `tiers`, `capabilities`, `long_context_tokens`, `cache` |
| `custom_providers.json` | Per provider: `style`, `base_url`, `headers`, `models` |

Files that Ziro writes start with `# yaml-language-server: $schema=...`. Keep that line: an editor uses it to mark
mistakes. Add it to your own files, for example
`# yaml-language-server: $schema=https://ziro-agent.com/schemas/v1/agent-settings.schema.json`
(`layer-settings`, `registry`, `flavour` and `theme` exist too).
