# `@` file references and media input: design

Status: approved in conversation 2026-10-03, pending written-spec review.
Branch: `feat/at-file-references`.

## 1. Goal

Replace the `/img` command with inline `@path` references. While typing a
message the user points at any file or folder in the project with `@`; a
fuzzy picker suggests ranked, gitignore-respecting paths. On send:

- media files (image, audio, video, PDF) reach the model as native content
  blocks when the active provider + model accept that kind;
- other files are read through the real `read_file` tool, and folders are
  listed through `glob_files`, before the model's first step;
- the agent's own `read_file` on a media file also delivers the media.

Nothing is silently dropped and no turn fails because of media: anything a
model cannot take becomes a visible text stub.

### Success criteria

1. `explain @src/a.py and @docs/shot.png` works identically in the TUI, `-p`,
   the plain REPL, and queued jobs.
2. Typing `@` in the TUI opens a fuzzy picker of project files and folders
   that never lists gitignored or `deny_paths` entries.
3. Switching from a vision model to a text-only model mid-thread never makes a
   later turn fail.
4. A thread with images does not grow by the image size on every checkpoint
   step.
5. `mypy .` green; full unit suite green; picker snapshot regenerated on Linux.

### Decisions (from the design conversation)

| # | Question | Decision |
|---|---|---|
| D1 | Non-media `@file` on send | Pre-read via a synthetic `read_file` tool call + result |
| D2 | `/img`, `--attach` | Remove `/img` (pointer notice); keep `--attach` as the explicit out-of-project path |
| D3 | Agent's own `read_file` on media | Return media to the model on every provider via a follow-up user-role message |
| D4 | PDF | No special path: one more media kind (`file`); native or stub |
| D5 | Custom providers | Optional `input_modalities` config field, default text-only |
| D6 | Unknown capability | Permissive: send natively, on provider 400/422 retry once stubbed, remember for the session |
| D7 | Picker search | Fuzzy across the project, path list from `git ls-files`, `os.walk` fallback |
| D8 | Multiple references | Yes, up to `max_refs_per_turn` (default 20) |

### Non-goals

- Office files (docx/xlsx/pptx): stub only, pointing at the existing skill.
- URL references (`@https://...`).
- A picker in the plain (non-TUI) REPL; it parses `@` but has no popup.
- Telegram: keeps its download-then-attach path (it feeds the same pipeline).
- Text extraction from PDFs (the `pdf` skill covers it).

## 2. Reference syntax and resolution

New module `packages/ziro-core/src/ziro/io/references.py` (replaces
`parse_attachments` everywhere).

- Grammar: `@<path>` or `@"<path with spaces>"`, recognized only at the start
  of the input or after whitespace (`(?<!\S)@`). `foo@bar.com` never matches.
- Resolution reuses `ziro.fs.tools._resolve` (promoted to a public
  `resolve_project_path`): project-root confinement, `deny_paths`, symlink
  resolution. `tmp://` is not accepted after `@`.
- A token is a reference only if the resolved path exists (file or dir).
  Otherwise it stays literal text (`@alice`, `@here`). If the exact path is
  missing, trailing `.,;:!?)` are stripped and resolution retried once.
- The `@path` text stays in the user message so the model knows what was
  referred to. Duplicate references collapse to one.
- More than `max_refs_per_turn` references: the extra ones stay literal and a
  notice is emitted.
- Output: `ParsedInput(text: str, refs: list[Ref])`, `Ref(path: Path,
  rel: str, kind: Literal["text", "dir", "image", "audio", "video", "file", "binary"])`.

`kind` is decided by extension (one table, `ziro/io/media.py`):

| kind | extensions | modality name |
|---|---|---|
| image | png jpg jpeg gif webp | `image` |
| audio | wav mp3 | `audio` |
| video | mp4 webm mov | `video` |
| file | pdf | `file` |
| binary | anything else whose first 1 KiB has a NUL byte (docx, xlsx, zip, ...) | none |
| text | everything else | none |
| dir | directories | none |

### `--attach`

`--attach <path>` (interactive and `-p`) stays. It may point outside the
project root (explicit CLI consent) but `deny_paths` still applies. It feeds
the same `Ref` list, so it gets the same media pipeline.

### `/img` removal

`/img` is unregistered. Typing it prints
`/img was removed: reference files inline with @path`. `--attach` help text
and the REPL banner are updated.

## 3. What a reference becomes on send

`runner.make_human` (and the REPL / worker / `-p` call sites that build a
human message) produce one `HumanMessage`:

- `content`: the user text, plus one media block per media ref (section 4).
- `additional_kwargs["ziro_refs"]`: the non-media refs as
  `[{"rel": ..., "kind": "text" | "dir" | "binary"}]`.

`make_human`'s signature and return type do not change, so its ~10 callers
(TUI, `agent.py`, `chat_once`, evals, demo, test fakes) are untouched.

### New graph node `expand_refs`

Inserted after `input_guard` (or at entry when there is no input guard) and
before `agent`. For the latest real `HumanMessage` carrying `ziro_refs`:

- `text` ref: one `read_file(path=rel)` call.
- `dir` ref: one `glob_files(pattern="**/*", path=rel)` call.
- `binary` ref: one `read_file` call; `read_file` returns the binary stub
  (section 5) naming the skill to use where one exists.

All calls go in ONE synthetic `AIMessage(content="", tool_calls=[...])`,
followed by one `ToolMessage` per call, produced by invoking the real tool
objects with the turn's `RunnableConfig` (so `tmp://`, thread id, gitignore,
deny rules, size caps, and truncation notes all behave exactly as when the
agent calls them). The node is idempotent: it marks the HumanMessage handled
(`ziro_refs_expanded`) so a resumed / re-entered graph does not re-read.

Rules:

- **Permissions.** `@` is user consent: no HITL prompt. If the agent's
  permission policy resolves `read_file` / `glob_files` to `deny`, the ref is
  refused with a notice and not read.
- **No fs tools bound.** If the agent has no `fs` namespace, a synthetic tool
  call would reference a tool the provider has no schema for (native
  Anthropic rejects this). The node instead appends the same content as a
  text block on a tagged synthetic HumanMessage (`ziro_ref_inline`).
- **Progressive tool loading.** If `fs` exists but is not yet active, the
  node activates the `fs` namespace for the turn, so a follow-up `read_file`
  from the model works.
- **Hooks.** PreToolUse/PostToolUse hooks do not fire for synthetic calls
  (user-initiated, documented).
- **Notices.** "attached: a.py, shot.png", every refusal, stub, and the
  retry notice (section 4) are appended to a new `AgentState` key
  `turn_notices: list[str]` (append reducer; `expand_refs` resets it at the
  start of each real user turn). No new stream mode: the TUI already receives
  full state on `values` events (`runner._invoke`) and renders new entries as
  dim lines; `-p` / `print_once` read the final state and print them to
  stderr (JSON mode: a `notices` array). The graph thread never writes
  stdout/stderr.

## 4. Media pipeline

### Content-addressed media store

LangGraph checkpoints the whole message list at every step, so an inline
base64 image is duplicated once per step (today's `/img` already has this
bloat). Media bytes therefore live outside state:

- `ziro/io/media_store.py`: `put(path) -> sha256` copies bytes to
  `<data_dir>/media/<sha256>.<ext>` (no-op if present); `get(sha) -> bytes | None`.
- State holds a LangChain v1 standard block plus a reference, e.g.
  `{"type": "image", "mime_type": "image/png", "ziro_media": "<sha>",
  "ziro_name": "src/ui/shot.png", "ziro_bytes": 84211, "ziro_dims": [1280, 720]}`.
- Size is capped per kind before `put` (`attachment_policy.yaml`); over-cap
  refs become a stub plus a notice, never stored.
- GC: media referenced by a thread is deleted with the thread; an orphan sweep
  rides the existing scratch `gc_sweep` TTL. A missing blob hydrates to the
  stub `[image src/ui/shot.png no longer available]`.

### Agent `read_file` on media (D3)

`read_file` switches to `response_format="content_and_artifact"`.

- Text files: unchanged content, artifact `None`.
- Media files: content is a stub `[image src/ui/shot.png: png 1280x720, 84 KB,
  attached below]`, artifact is the stored media block.
- A new graph step after `tools` (`attach_tool_media`) collects every media
  artifact from that tool round and appends ONE `HumanMessage` holding the
  blocks, tagged `additional_kwargs["ziro_media_followup"] = True`. It sits
  after all `ToolMessage`s of the round (OpenAI requires them to be
  contiguous after the tool-calling AIMessage).
- Same pattern on all providers. No provider-specific tool-result media.

### Capability facade

`ziro.llm.capabilities.input_modalities(model, provider) -> frozenset[str] | None`
replaces `supports_multimodal` (all callers migrated, old name removed).
`CapabilitySource.supports_multimodal` becomes `input_modalities`.

| provider | source |
|---|---|
| OpenRouter | catalog `architecture.input_modalities` (already parsed); `image_url` param implies `image`; empty catalog entry -> `None` |
| Anthropic | `{text, image, file}` |
| OpenAI | heuristic: `gpt-4o*`, `gpt-4.1*`, `gpt-5*`, `o3*`, `o4*` -> `{text, image, file}`; ids containing `audio` add `audio` |
| custom | new optional `input_modalities: list[str]` on the custom provider config; default `{text}`. Added to the pydantic model, the JSON schema under `apps/web/public/schemas/v1/`, and `ziro config doctor` |

### The send-time filter

`ziro/io/media_filter.py: prepare_for_model(messages, model, provider, *,
text_only=False) -> list[BaseMessage]`, called in `agent_node` on
`clean_messages` (next to `_strip_malformed_thinking` / `_pair_tool_calls`)
and in the compaction summarizer with `text_only=True`.

For each media block, on a COPY (state is never mutated):

- modality accepted (or unknown, `None`) and blob present: hydrate to base64.
  Video for OpenRouter becomes `{"type": "video_url", "video_url": {"url":
  "data:...;base64,..."}}` (ChatOpenAI passes unknown block types through;
  verified in langchain-openai 1.3.0 `_format_message_content`).
- modality rejected, or `text_only`: replace with a text block stub, e.g.
  `[image src/ui/shot.png: png 1280x720, 84 KB, not sent: model has no image input]`.
  PDF / audio / video stubs name the skill to use when one exists.

Because the filter runs on every call against the current model, switching
models mid-thread re-filters the whole history: old images become stubs for a
text-only model and come back when switching to a vision model.

### Unknown-capability retry (D6)

In `agent_node`'s invoke loop: if the call raises a provider bad-request
(HTTP 400/422 from openai / anthropic / httpx) AND the outgoing messages
contained any hydrated media block, retry once with every media block
stubbed, record `(provider, model, kinds)` as rejected in a process-level
session map consulted by `input_modalities`, and add the notice
`model rejected media; sent as text` to `turn_notices`. Any other error, or a request with no
media, follows the existing retry path unchanged.

## 5. `read_file` and `glob_files` changes

- `read_file` on a media kind: section 4.
- `read_file` on a `binary` kind: `[binary file: report.docx, 41 KB. Use the
  docx skill to read it.]` (skill hint for docx/xlsx/pptx/pdf, generic
  otherwise). Replaces `[binary file not shown]`.
- `glob_files` skips `cfg.ignore_dirs` while walking (as `grep` already does),
  so `@.` does not list `.venv` / `node_modules`.

## 6. Synthetic messages audit

Tags in use after this change: `reprompt_nudge`, `budget_nudge` (existing),
`ziro_media_followup`, `ziro_ref_inline` (new). Add one helper
`is_synthetic_human(m) -> bool` in `ziro/graph/state.py` and route every
"latest real user message" scan through it:

- `collect_turn_reply` (`graph/state.py`): currently stops at ANY HumanMessage,
  so a follow-up message would truncate the reply. Must skip synthetic ones.
- `tool_round_count` (`graph/nodes.py`) and `_empty_reply_streak`
  (`graph/graph.py`): replace their inline tag checks with the helper.
- `expand_refs`, compaction's keep-recent boundary, step-limit logic, input
  guard: plan task greps `HumanMessage` / `type == "human"` across
  `ziro/` and `app/` and routes each through the helper.
- TUI `_replay_history`: skip synthetic HumanMessages; for a real one render
  the text plus a dim `attached: a.py, shot.png` line from `ziro_refs` and the
  media blocks' `ziro_name`.
- `threads_index.title_from_content` / `record_turn`: already text-only;
  verify follow-ups never become the indexed message.

### Token counting

`compaction/tokenizer._message_text` ignores non-text blocks today, so the
context badge undercounts. Add per-kind estimates for media blocks: image
`min(1600, ceil(w*h/750))` (fallback 1000 when dims unknown), PDF / audio /
video `ceil(bytes/4)` capped at the model context. Stubs count as text.

## 7. TUI picker

### Path list (`app/tui/path_index.py`)

- Source: `git ls-files --cached --others --exclude-standard -z` run from the
  workspace root. Git applies nested `.gitignore`, negation, and the global
  excludes file. Directories are derived from file parents.
- Fallback (not a repo / no git / non-zero exit): `os.walk` pruning
  `ignore_dirs` and using `_GitignoreOracle` (shared from `ziro.fs.tools`).
- Both: drop entries matching `deny_paths`; cap at 50,000 entries.
- Built in a worker thread (subprocess output captured; nothing written to
  stdout/stderr). Rebuilt lazily when `@` opens and the list is older than
  5 s; stale results show meanwhile. In memory only.

### Trigger and ranking

- `CommandSuggestions` gains an `@` mode. The app passes the text BEFORE THE
  CURSOR; the mode activates when it matches `(?<!\S)@("[^"]*|\S*)$`.
- Ranking: `textual.fuzzy.Matcher` score; ties broken by basename match, then
  shorter path, then path order. Folders show a trailing `/`.
- Empty query (`@` alone): most recently modified files first, then top-level
  entries.
- Selection (Tab / Enter) replaces ONLY the `@token` under the cursor (current
  completion overwrites the whole input; this mode must not). Paths with
  spaces are inserted quoted. A file inserts `@path ` and closes the popup; a
  folder inserts `@dir/` and keeps it open to drill down. Esc closes. Enter
  with the popup open selects, never submits.
- Multiple refs: the popup re-opens at every new `@`.

## 8. Configuration

`attachment_policy.yaml` (`AttachmentConfig`) gains:

```yaml
max_refs_per_turn: 20
max_bytes:            # raw bytes before encoding
  image: 4000000
  audio: 10000000
  video: 20000000
  file: 20000000
```

`max_image_bytes` / `allowed_image_types` are removed (folded into the kind
table and `max_bytes`); the config schema, `effects.py`, and
`ziro config doctor` follow (per the config-schemas rollout rule that
`effects.py` tracks loaders).

## 9. Security

- `@` resolution: project-root confinement, `deny_paths`, symlink resolution,
  gitignore (via `read_file`, which refuses gitignored files; the picker
  hides them, a typed reference to one is refused with a notice).
- `--attach`: out-of-project allowed, `deny_paths` still enforced.
- No HITL for user-initiated reads, but a `deny` permission still refuses.
- Media store lives under the data dir, named by content hash; no
  user-controlled path component.
- A subagent does not inherit the parent's references (unchanged behavior).

## 10. Docs

- `apps/docs/interfaces/commands.mdx`: remove `/img`.
- New page `apps/docs/interfaces/file-references.mdx` (syntax, picker,
  media behavior per provider, stubs, `--attach`).
- README, `AGENTS.md` (new gotcha: synthetic HumanMessage tags +
  `is_synthetic_human`), `configuring-ziro-agents` skill (attachment policy
  fields, custom `input_modalities`).
- No em-dashes in any user-facing text.

## 11. Testing

Unit:
- reference parser: start/after-whitespace only, email ignored, quoted paths,
  trailing punctuation, nonexistent stays literal, dedup, cap, escape attempts
  (`@../x`, absolute, symlink out), deny_paths.
- kind table, media store put/get/missing, size caps.
- `input_modalities` per provider incl. custom config; session rejection map.
- filter: accepted / rejected / unknown / text_only / missing blob / OpenRouter
  video conversion / state not mutated.
- `expand_refs`: text, dir, binary, deny permission, no-fs inline fallback,
  idempotence, activates fs namespace.
- `read_file` media artifact + `attach_tool_media` ordering with parallel calls.
- `collect_turn_reply` / `tool_round_count` / `_empty_reply_streak` with
  synthetic messages.
- retry: 400 with media retries stubbed once; 400 without media does not.
- tokenizer media estimates.
- path index: git source, fallback walk, gitignore, deny, cap; ranking order;
  token-only replacement; quoted insert; folder drill-down.

TUI: picker snapshot (regenerate on Linux/WSL in a /tmp clone, see CRLF note);
pilot test typing `@sh`, Tab, Enter.

E2E: `-p "summarize @README.md"` with a fake LLM asserts the synthetic
`read_file` pair precedes the first model call; `-p` with `@img.png` on a
text-only fake model asserts the stub.

`mypy .` green; no declared `Any` in new code.
