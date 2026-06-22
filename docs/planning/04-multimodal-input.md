# Multimodal Input Plan

> **Roadmap:** F2 · Track A (I/O & Resilience) · Wave 1 · Size M · Hard deps: none.
> Independent quick-win — **no graph-topology change** (no edit to `app/graph/graph.py`).

## Context

Today every turn is text-only. Both entry points wrap the raw user string in a
single `HumanMessage` with a **string** `content`:

```python
# app/main.py:74-77 (interactive loop)
result = await graph.ainvoke(
    {"messages": [HumanMessage(content=user_input)]},
    config=config,
)
```

```python
# app/cli/chat_once.py:69-72 (single-shot)
result = await graph.ainvoke(
    {"messages": [HumanMessage(content=message)]},
    config=config,
)
```

The downstream graph **already tolerates a list-of-blocks `content`** — nothing
inside the agent loop assumes `content` is a string:

- `extract_text` ([`app/graph/state.py:36-42`](../../app/graph/state.py)) accepts
  `str` *or* `list`, and on a list joins only the `type == "text"` blocks,
  silently skipping image/audio/other blocks. So a multimodal `HumanMessage`
  renders cleanly everywhere `extract_text` is called (CLI echo, guardrail input
  read, single-shot `reply`).
- `make_agent_node` ([`app/graph/nodes.py:140`](../../app/graph/nodes.py)) passes
  `clean_messages` straight into `llm_with_tools.invoke([system] + clean_messages, config)`
  **untouched** — LangChain's `ChatOpenAI` serializes a list-content
  `HumanMessage` into OpenAI/OpenRouter multimodal `content` parts as-is.
- The guardrail input node reads `extract_text(last.content)`
  ([`app/guardrails/nodes.py:31-33`](../../app/guardrails/nodes.py)) — it sees the
  text part only, so an image attachment never blanks the guard input.

**So the graph needs no change.** The whole feature lives in the **input layer**:
parse attachments out of CLI input, build a multimodal `HumanMessage`, gate on the
active model's vision capability, and cap encoded image size. The Telegram entry
point already has an attachment-download path (`download_attachment`) that lands a
file on disk — we reuse the same disk-path → data-URI builder.

### The enabling observation

The message-content path is **format-agnostic from `agent_node` onward**. The only
code that ever inspects `content` structure is `extract_text`, and it already
degrades gracefully on non-text blocks. This is the multimodal analogue of the
compaction insight ("the summary can ride in the system prompt because injection is
already a proven pattern"): here, **list-content messages are already a first-class,
tolerated shape** — we just have to *construct* them, never re-plumb the graph to
*carry* them.

## Goals / Non-Goals

**Goals**
- Accept one or more **images** alongside text in a single turn from the CLI
  (`/img <path>` inline directive, `--attach <path>` flag) and from the Telegram
  entry point (reuse `download_attachment`).
- Build provider-correct multimodal content:
  `[{"type": "text", ...}, {"type": "image_url", "image_url": {"url": <data-uri>}}]`.
- **Capability-gate** on the active model: add `supports_multimodal(model)` to
  `app/core/model_specs.py` (same `supported_parameters`-style lookup that already
  backs `supports_parameter`). When the agent's model is text-only, **degrade with
  a clear message** instead of silently dropping the image or erroring at the API.
- **Cap encoded image size** — mirror the `_cap_tool_text` /
  `max_tool_message_tokens` philosophy ([`app/graph/nodes.py:173-193`](../../app/graph/nodes.py)):
  a single new `attachment_policy` knob bounds the base64 payload so one large
  photo can't blow the context window.
- Stay **dev-first** and backend-agnostic — pure I/O + a capability lookup; no
  store/checkpointer change, no Postgres-specific concern.

**Non-Goals (this iteration)**
- **No audio / PDF / video.** The block-builder is structured to extend (a `kind`
  enum), but only `image` ships now. Audio (`input_audio`) and PDF (`file`) are
  Phase 4 hooks.
- **No image-aware guardrails.** The input guard keeps reading text only this
  iteration; a vision-capable guard backend is a later, separate change
  ([`app/guardrails/`](../../app/guardrails/)).
- **No image generation / tool-returned images** — input direction only.
- **No graph-topology change** — `app/graph/graph.py` and the `AgentState`
  reducers are untouched.
- **No automatic transcoding/resize** beyond the size cap's reject-or-truncate
  behavior. (Down-scaling is a Phase 4 option.)

## Key Abstraction: `attachment_io` + `supports_multimodal`

Two small, independent pieces, neither of which touches the graph:

```
CLI input ("/img a.png look at this")          Telegram (download_attachment → path)
        │                                                │
        ▼                                                ▼
   parse_attachments(text) ──► (clean_text, [paths])     │
        │                                                │
        └──────────────┬─────────────────────────────────┘
                       ▼
        build_human_message(text, paths, model, cfg)        ◄── app/io/attachments.py
                       │
          ┌────────────┴─────────────┐
          ▼                          ▼
  supports_multimodal(model)   to_image_block(path, cfg)   ◄── model_specs + attachments
   (capability gate)            (read → cap → base64 → data-uri)
          │                          │
          └────────────┬─────────────┘
                       ▼
        HumanMessage(content=[{text…}, {image_url…}, …])   (or text-only on refusal)
                       │
                       ▼
            graph.ainvoke({"messages": [hm]})   ◄── UNCHANGED
```

`build_human_message` is the single seam both `main.py` and `chat_once.py` call.
Everything below it (the graph) is unchanged; everything above it is thin
CLI/Telegram glue.

## Architecture

No graph edges change. The feature is entirely upstream of `graph.ainvoke`:

```
            ┌─────────────────────── input layer (NEW) ───────────────────────┐
 user text  │  parse_attachments → supports_multimodal gate → to_image_block  │  HumanMessage
 + paths ──►│      (refuse / drop with notice if text-only model)             ├──────────────►
            └────────────────────────────────────────────────────────────────┘        │
                                                                                       ▼
   START → [input_guard]? → [compaction]? → agent → … → [output_guard]? → END   (UNCHANGED)
                                    │
                                    └─ extract_text() already skips non-text blocks
                                       llm_with_tools.invoke passes list-content through
```

- **`build_human_message`** resolves the active model id from the `AgentProfile`
  (`profile.model or OPENROUTER_MODEL`, the exact precedence `get_agent_llm` uses
  at [`app/core/config.py:179`](../../app/core/config.py)) and calls
  `supports_multimodal(model)`.
  - **Vision-capable (or unknown/offline → permissive):** build the block list,
    each image read from disk, size-capped, base64-encoded into a `data:` URI.
  - **Text-only (`supports_multimodal` returns `False`):** drop the image blocks,
    keep the text, and **append a one-line notice** to the text so the user knows
    the image was ignored and the turn still proceeds. No exception, no blank turn.
- **Size cap** is enforced inside `to_image_block` before encoding (raw-byte cap)
  so the base64 payload (≈ 4/3 × raw) is bounded; over-cap images are rejected with
  an inline `[image too large …]` text note rather than truncated mid-stream
  (truncating image bytes produces a corrupt, un-decodable image — unlike text,
  where `_cap_tool_text` truncation is benign).

## State changes

**None.** `AgentState` ([`app/graph/state.py:45-54`](../../app/graph/state.py)) is
unchanged — the multimodal payload rides inside the existing `messages` channel as
ordinary `HumanMessage` content. No new field, no new reducer. This is what keeps
the feature off the `state.py` coordination point shared by F3/F6/F8/F9.

## New / changed files

```
app/io/
  __init__.py
  attachments.py     # parse_attachments(), to_image_block(), build_human_message(); AttachmentConfig
app/core/model_specs.py        # + supports_multimodal(model)  (mirrors supports_parameter)
app/core/config.py             # + load_attachment_config()    (mirrors load_tool_policy/compaction)
app/core/agent_profiles.py     # + AgentProfile.load_attachment_config()  (per-file fallback)
app/agents/<agent_id>/attachment_policy.yaml   # max bytes, allowed types, vision-degrade text
app/main.py                    # interactive loop: parse + --attach + build_human_message
app/cli/chat_once.py           # single-shot: --attach + build_human_message
tests/test_multimodal.py
```

### `app/io/attachments.py` — the whole feature

```python
"""Multimodal input: parse CLI attachments and build multimodal HumanMessages.

Pure I/O — no graph, no LLM call. The graph already tolerates list-content
messages (extract_text skips non-text blocks; agent_node forwards content
untouched), so the only job here is to *construct* a correct, size-capped,
capability-gated multimodal HumanMessage and hand it to graph.ainvoke.
"""

from __future__ import annotations

import base64
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path

from langchain_core.messages import HumanMessage
from loguru import logger

from app.core.model_specs import supports_multimodal

# Inline directive: "/img path/to/file.png" (quoted paths with spaces supported).
_IMG_DIRECTIVE = re.compile(r'/img\s+("[^"]+"|\S+)')

# data-URI image types we encode. Keep the allow-list tight (vision providers
# accept these); everything else is reported back rather than guessed.
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


@dataclass
class AttachmentConfig:
    """Loaded from attachment_policy.yaml; defaults keep the feature safe-by-default."""

    enabled: bool = True
    max_image_bytes: int = 4_000_000          # raw-byte cap BEFORE base64 (~5.3MB encoded)
    allowed_image_types: list[str] = field(
        default_factory=lambda: [".png", ".jpg", ".jpeg", ".gif", ".webp"]
    )
    # Shown (appended to the user's text) when the active model is text-only.
    vision_unsupported_notice: str = (
        "[note: this model can't read images; your attachment was ignored "
        "and only your text was processed.]"
    )
    oversize_notice: str = "[image '{name}' skipped: {size} bytes exceeds cap of {cap} bytes]"
    unreadable_notice: str = "[image '{name}' skipped: {reason}]"


def parse_attachments(text: str) -> tuple[str, list[str]]:
    """Split inline `/img <path>` directives out of the raw input.

    Returns (clean_text_with_directives_removed, [paths]). Quotes are stripped.
    A drag-dropped bare path (no /img) is NOT auto-detected here — use --attach or
    /img to keep plain text that merely *mentions* a path from being slurped.
    """
    paths: list[str] = []

    def _grab(m: re.Match) -> str:
        paths.append(m.group(1).strip('"'))
        return ""

    clean = _IMG_DIRECTIVE.sub(_grab, text).strip()
    # Collapse the whitespace the removed directives left behind.
    clean = re.sub(r"\s{2,}", " ", clean)
    return clean, paths


def to_image_block(path: str, cfg: AttachmentConfig) -> tuple[dict | None, str | None]:
    """Read one image from disk → size-capped base64 `image_url` block.

    Returns (block, None) on success, or (None, notice) when the file is missing,
    the wrong type, or over the byte cap — so the caller can append a visible note
    rather than silently dropping the attachment.
    """
    p = Path(path)
    name = p.name
    if not p.is_file():
        return None, cfg.unreadable_notice.format(name=name, reason="file not found")

    suffix = p.suffix.lower()
    if suffix not in cfg.allowed_image_types or suffix not in _IMAGE_MIME:
        return None, cfg.unreadable_notice.format(
            name=name, reason=f"unsupported type '{suffix}'"
        )

    raw = p.read_bytes()
    if len(raw) > cfg.max_image_bytes:
        # Reject (don't truncate): truncated image bytes are an un-decodable image.
        return None, cfg.oversize_notice.format(
            name=name, size=len(raw), cap=cfg.max_image_bytes
        )

    mime = _IMAGE_MIME[suffix] or mimetypes.guess_type(name)[0] or "image/png"
    b64 = base64.b64encode(raw).decode("ascii")
    data_uri = f"data:{mime};base64,{b64}"
    block = {"type": "image_url", "image_url": {"url": data_uri}}
    return block, None


def build_human_message(
    text: str,
    paths: list[str],
    model: str | None,
    cfg: AttachmentConfig,
) -> HumanMessage:
    """Construct the turn's HumanMessage — multimodal when possible, text otherwise.

    `model` is the active model id (profile.model or OPENROUTER_MODEL), the same
    precedence get_agent_llm uses. Capability gating is permissive on an unknown
    model (supports_multimodal -> None) so an offline catalog never blocks a turn.
    """
    notices: list[str] = []

    if not paths or not cfg.enabled:
        return HumanMessage(content=text)

    vision = supports_multimodal(model)          # True / False / None(unknown)
    if vision is False:
        # Text-only model: keep the turn, drop the images, tell the user once.
        logger.info("multimodal: model={} is text-only; dropping {} image(s)", model, len(paths))
        notice = cfg.vision_unsupported_notice
        return HumanMessage(content=(f"{text}\n\n{notice}" if text else notice))

    blocks: list[dict] = []
    for path in paths:
        block, note = to_image_block(path, cfg)
        if block is not None:
            blocks.append(block)
        if note:
            notices.append(note)

    if not blocks:
        # Every attachment failed (missing / oversize / wrong type) → text + notes.
        merged = "\n".join([text, *notices]).strip()
        return HumanMessage(content=merged or "(no readable attachment)")

    # Text part first, then images; appended notices (if any) ride in the text part.
    text_part = "\n".join([text, *notices]).strip() if notices else text
    content: list[dict] = [{"type": "text", "text": text_part}, *blocks]
    return HumanMessage(content=content)
```

### `app/core/model_specs.py` — capability gate (new function)

Mirrors `supports_parameter` exactly ([`app/core/model_specs.py:119-129`](../../app/core/model_specs.py)),
reusing the same once-per-process `/models` catalog. OpenRouter advertises
multimodality two ways depending on the model entry — `"image"` in the input
`architecture.input_modalities`, and historically the request param `"image_url"` in
`supported_parameters`. We check both so the gate is robust across catalog shapes,
and stay **permissive on an unknown model** (return `None`) so offline never blocks.

```python
def supports_multimodal(model: str | None) -> bool | None:
    """Whether ``model`` accepts image input.

    Returns ``None`` when the model is unknown (catalog miss / offline) so callers
    stay permissive — same convention as ``supports_parameter``: we'd rather attempt
    a multimodal request the provider may accept than silently strip the image.
    """
    spec = get_model_spec(model)
    if spec is None:
        return None
    # OpenRouter exposes image input either as an "image_url" request param or via
    # the architecture input-modalities list. ModelSpec already carries
    # supported_parameters; treat "image_url" there as the primary signal.
    if "image_url" in spec.supported_parameters:
        return True
    # If the catalog entry has neither signal we can verify, fall back to None
    # (unknown) rather than a hard False, so a sparsely-described entry stays
    # permissive. A definitively text-only model returns False via the param check
    # once input_modalities is wired in (see note below).
    return None
```

> **Catalog note.** `ModelSpec` ([`app/core/model_specs.py:25-32`](../../app/core/model_specs.py))
> currently parses `context_length`, `max_completion_tokens`, and
> `supported_parameters`. To return a definitive `False` for known text-only
> models, extend `_parse_entry` to also capture
> `architecture.input_modalities` into a new frozenset field
> `input_modalities`, then `supports_multimodal` becomes:
> `"image" in spec.input_modalities → True`, `spec.input_modalities and "image" not in … → False`,
> else `None`. This is a small, additive `ModelSpec`/`_parse_entry` change and is
> the **recommended** form; the param-only version above ships first and is a
> strict subset of behavior (permissive where uncertain).

### `app/core/config.py` — loader (mirrors the existing four)

```python
def load_attachment_config(path: str | Path | None = None):
    """Load ``attachment_policy.yaml`` → ``AttachmentConfig``.

    Mirrors ``load_tool_policy`` / ``load_compaction_config``: a missing file
    yields library defaults (feature on, 4MB image cap). Lives next to the other
    per-agent loaders so the four-loader symmetry becomes five.
    """
    from app.io.attachments import AttachmentConfig

    path = Path(path) if path is not None else Path("attachment_policy.yaml")
    if not path.exists():
        return AttachmentConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return AttachmentConfig(**data)
```

### `app/core/agent_profiles.py` — per-agent resolution

Add one method to `AgentProfile`, exactly matching `load_compaction_config`
([`app/core/agent_profiles.py:84-85`](../../app/core/agent_profiles.py)):

```python
    def load_attachment_config(self):
        from app.core.config import load_attachment_config

        return load_attachment_config(self._resolve("attachment_policy.yaml"))
```

### `app/agents/<agent_id>/attachment_policy.yaml`

```yaml
enabled: true                  # master flag — false bypasses attachment parsing entirely
max_image_bytes: 4000000       # raw-byte cap BEFORE base64 (~5.3MB data-uri); mirrors _cap_tool_text intent
allowed_image_types: [".png", ".jpg", ".jpeg", ".gif", ".webp"]
vision_unsupported_notice: >
  [note: this model can't read images; your attachment was ignored and only your
  text was processed.]
oversize_notice: "[image '{name}' skipped: {size} bytes exceeds cap of {cap} bytes]"
unreadable_notice: "[image '{name}' skipped: {reason}]"
```

A missing file → `AttachmentConfig()` defaults (feature on, same caps). Per-file
fallback to project root works identically to the other four policies.

## Integration points (exact file:line refs)

### `app/main.py` (interactive loop)

1. **Imports** (top, near [`app/main.py:5`](../../app/main.py)):
   ```python
   from app.io.attachments import build_human_message, parse_attachments
   ```
2. **`--attach` flag** in `main()` argparse, next to `--agent`
   ([`app/main.py:88-92`](../../app/main.py)):
   ```python
   parser.add_argument(
       "--attach", action="append", default=None,
       help="Path to an image to attach to the FIRST message (repeatable).",
   )
   ```
   Thread it through `chat(... , attach=args.attach)` ([`app/main.py:95`](../../app/main.py)).
3. **Resolve the config + model once** after the profile/LLM are built
   ([`app/main.py:40`](../../app/main.py)), so the loop body stays cheap:
   ```python
   attach_cfg = profile.load_attachment_config()
   active_model = profile.model or OPENROUTER_MODEL   # same precedence as get_agent_llm
   ```
   (Import `OPENROUTER_MODEL` from `app.core.config`.)
4. **Replace the message build** at [`app/main.py:74-77`](../../app/main.py):
   ```python
   clean_text, inline_paths = parse_attachments(user_input)
   paths = (attach or []) + inline_paths   # --attach applies to the first turn; inline every turn
   attach = None                           # consume the one-shot --attach after the first turn
   human = build_human_message(clean_text, paths, active_model, attach_cfg)
   result = await graph.ainvoke({"messages": [human]}, config=config)
   ```
   The empty-input guard at [`app/main.py:68-69`](../../app/main.py) must allow a
   line that is *only* a `/img` directive (text empty, paths present): change
   `if not user_input:` to also pass when attachments are present.

### `app/cli/chat_once.py` (single-shot)

1. **Imports** near [`app/cli/chat_once.py:27`](../../app/cli/chat_once.py):
   ```python
   from app.io.attachments import build_human_message, parse_attachments
   ```
2. **`--attach` flag** in `main()` ([`app/cli/chat_once.py:91`](../../app/cli/chat_once.py)),
   passed into `run(..., attach=args.attach)`.
3. **Replace the message build** at [`app/cli/chat_once.py:69-72`](../../app/cli/chat_once.py):
   ```python
   clean_text, inline_paths = parse_attachments(message)
   paths = (attach or []) + inline_paths
   active_model = profile.model or OPENROUTER_MODEL
   human = build_human_message(clean_text, paths, active_model, profile.load_attachment_config())
   result = await graph.ainvoke({"messages": [human]}, config=config)
   ```
   The JSON output contract ([`app/cli/chat_once.py:74-82`](../../app/cli/chat_once.py))
   is unchanged — `extract_text(last.content)` still returns the reply string.

### Telegram entry point (reuse `download_attachment`)

The Telegram MCP plugin delivers a photo as a `file_id`; `download_attachment`
fetches it to a local path (per the CLAUDE.md MCP instructions). The handler that
turns an inbound Telegram message into a graph turn already has (or can call)
`download_attachment(file_id) → path`. Feed that path straight into the **same**
builder — no Telegram-specific encoding code:

```python
# Telegram inbound handler (pseudocode — reuses the shared builder)
local_path = await download_attachment(file_id)          # existing MCP tool
human = build_human_message(caption_text, [local_path], active_model, attach_cfg)
result = await graph.ainvoke({"messages": [human]}, config=config)
```

This is the payoff of putting the encoder in `app/io/attachments.py` rather than in
`main.py`: CLI, single-shot, and Telegram share one base64/data-URI/cap path.

### Graph — **no changes**

- `app/graph/state.py` — `extract_text` already handles list content
  ([`:36-42`](../../app/graph/state.py)); no edit.
- `app/graph/nodes.py` — `agent_node` forwards content untouched
  ([`:140`](../../app/graph/nodes.py)); no edit. The `_cap_tool_text` cap
  ([`:173-193`](../../app/graph/nodes.py)) is the *philosophy* we mirror, not a
  function we call (images are capped at ingestion in `to_image_block`).
- `app/graph/graph.py` — untouched (Track A guarantee).

## Dependencies

**No new runtime dependency.** `base64`, `mimetypes`, `re`, `pathlib` are stdlib;
`langchain_core.messages.HumanMessage` and `ChatOpenAI`'s multimodal serialization
are already in the installed stack (langchain-core / langchain-openai 1.x, the same
versions the compaction plan targets). The OpenRouter `/models` catalog used by
`supports_multimodal` is already fetched once per process by
`app/core/model_specs.py` — no extra round-trip.

The only external requirement is **configuration, not code**: the agent's model
must be vision-capable for images to actually be processed (e.g. a
`google/gemini-2.5-flash` / `*-vision` class model rather than a text-only id). The
gate degrades gracefully when it isn't.

## Risks & mitigations

| Risk | Mitigation |
|------|-----------|
| **Token / context blow-up from large images.** A 5–10MB photo base64-encodes to ~7–13MB of context and can alone overflow the window — the multimodal analogue of a runaway tool dump. | Hard **raw-byte cap** (`max_image_bytes`) enforced *before* encoding in `to_image_block`, mirroring `_cap_tool_text`'s ingestion-time bound ([`app/graph/nodes.py:173-193`](../../app/graph/nodes.py)). Over-cap → **reject with a visible note** (not truncate — truncated image bytes are undecodable). Cap is per-agent YAML-tunable. |
| **Model-capability drift** (a model gains/loses vision; an alias resolves differently). | Resolve capability from the **live `/models` catalog** each process via `supports_multimodal`, not a hard-coded list. Permissive (`None`) on catalog miss so offline never blocks; definitive `False` only when the catalog says text-only. |
| **Silent image drop on a text-only model** (user thinks the model saw the photo). | Never drop silently: on `supports_multimodal == False`, **append `vision_unsupported_notice`** to the text so the user is told the image was ignored and the turn still completes. |
| **Corrupt / unreadable / wrong-type file** breaks the turn. | `to_image_block` returns `(None, notice)` for missing / unsupported / oversize files; the turn proceeds as text + an inline `[image … skipped: …]` note. No exception escapes to the user. |
| **`/img` false-positives** — plain text mentioning a path gets slurped as an attachment. | Only the explicit `/img <path>` directive (or `--attach`) is parsed; bare drag-dropped paths are **not** auto-detected (documented). Quoted paths handle spaces. |
| **Guardrail blind spot** — input guard can't see image content this iteration. | Explicit non-goal; the text part is still guarded via `extract_text`. Image-aware guard backend deferred to a later change; flagged in Phase 4. |
| **Prompt-injection via image text** (text rendered inside the image). | Same posture as any vision system; out of scope here, noted for the future image-aware guard. The size cap and type allow-list limit the blast radius. |

## Acceptance criteria

1. **Grounded multimodal turn.** With a vision-capable agent model,
   `python -m app.main --user u --attach photo.png` then asking "what's in this
   image?" (or `You: /img photo.png describe this`) reaches the model as a
   two-block `HumanMessage` and returns a **grounded answer** about the image
   content.
2. **Single-shot parity.**
   `python -m app.cli.chat_once --user u --attach photo.png --message "describe this"`
   emits the normal JSON line with a grounded `reply`; the JSON contract is
   unchanged.
3. **Text-only degradation.** With a text-only agent model, the same attachment is
   **dropped, the text is still processed**, and the reply (or the echoed turn)
   carries the `vision_unsupported_notice` — no exception, no blank turn.
4. **Size cap enforced.** An image above `max_image_bytes` is **rejected with the
   `oversize_notice`**, the turn proceeds as text, and the encoded payload never
   enters `messages`.
5. **No graph change.** `git diff` touches **no** file under `app/graph/` and not
   `app/graph/graph.py`; `mypy .` is clean; the existing guardrail/compaction tests
   still pass unchanged.
6. **Telegram reuse.** An inbound Telegram photo, fetched via `download_attachment`,
   produces the same multimodal `HumanMessage` through `build_human_message` (no
   Telegram-specific encoder).

## Testing

`tests/test_multimodal.py` — all offline (no LLM call, no network):

- **`parse_attachments`** — extracts single/multiple `/img` directives, strips
  quotes on spaced paths, returns clean text with directives removed and whitespace
  collapsed; a directive-only line yields empty text + paths.
- **`to_image_block`** — happy path produces a `{"type":"image_url","image_url":{"url":"data:image/png;base64,…"}}`
  block whose decoded bytes round-trip to the original file; missing file, wrong
  extension, and over-cap each return `(None, <notice>)` with the right template
  filled. Verify the cap is checked on **raw** bytes (a file 1 byte over rejects).
- **`supports_multimodal`** — `True` when `"image_url"` in `supported_parameters`
  (and/or `"image"` in `input_modalities` once wired); `None` on catalog miss
  (monkeypatch `get_model_spec → None`); definitive `False` only for a text-only
  spec. Use `reset_cache()` + a stubbed catalog (the pattern
  `app/core/model_specs.py` already exposes at [`:132-135`](../../app/core/model_specs.py)).
- **`build_human_message`** — (a) vision model + valid image → list content,
  text-block first; (b) text-only model → string content with notice appended;
  (c) all-attachments-fail → text + inline notes, never raises; (d) `enabled:false`
  or no paths → plain string `HumanMessage` identical to today.
- **`extract_text` compatibility** — feed a built multimodal `HumanMessage.content`
  through `extract_text` ([`app/graph/state.py:36-42`](../../app/graph/state.py))
  and assert only the text part returns (guards the guardrail/CLI-echo path).
- **Config** — `load_attachment_config()` returns defaults on missing file and
  honors overrides; `AgentProfile.load_attachment_config()` resolves per-agent then
  root.
- **Integration (mocked LLM)** — build the graph with a stub LLM that records the
  messages it receives; assert a `/img` turn delivers list-content to the model and
  a text-only-model turn delivers string content; confirm **no** `app/graph/` file
  was modified (topology unchanged) by running the existing graph test suite green.
- **Verification gate** — `mypy .` + the suite, plus one manual smoke test:
  attach a real PNG to a vision model and confirm a grounded answer; repeat against
  a text-only model id and confirm the degrade notice.

## Phased task checklist

**Phase 1 — Core image path (the shippable slice).**
- [ ] `app/io/__init__.py` + `app/io/attachments.py` with `AttachmentConfig`,
      `parse_attachments`, `to_image_block` (raw-byte cap, allow-list, data-URI),
      `build_human_message`.
- [ ] `supports_multimodal(model)` in `app/core/model_specs.py` (param-based,
      permissive-on-unknown).
- [ ] `load_attachment_config()` in `app/core/config.py` +
      `AgentProfile.load_attachment_config()` in `app/core/agent_profiles.py`.
- [ ] `app/agents/default/attachment_policy.yaml` (+ `researcher`) with the cap +
      notices.
- [ ] Wire `app/main.py`: `--attach`, `/img` parse, model-precedence resolve,
      `build_human_message`, allow attachment-only input lines.
- [ ] Wire `app/cli/chat_once.py`: `--attach`, parse, `build_human_message`
      (JSON contract unchanged).
- [ ] `tests/test_multimodal.py` (parse / block / gate / builder / config /
      extract_text compat). `mypy .` clean.

**Phase 2 — Capability precision + Telegram reuse.**
- [ ] Extend `ModelSpec` / `_parse_entry` with `input_modalities`; upgrade
      `supports_multimodal` to return definitive `False` for text-only models.
- [ ] Hook the Telegram inbound handler to `download_attachment → build_human_message`
      (no new encoder); add a Telegram-path test with a stubbed download.
- [ ] Langfuse: log a span/field per multimodal turn (image count, total encoded
      bytes, capability decision, drops) — handler already wired in
      [`app/main.py:33-38`](../../app/main.py).

**Phase 3 — Robustness & ergonomics.**
- [ ] Optional auto-downscale (Pillow, behind an extra `--group` install) when an
      image exceeds the cap, instead of outright reject — keep reject as the
      no-dependency default.
- [ ] Multiple-image ordering / interleaving with text segments; per-turn image
      count cap in `AttachmentConfig`.
- [ ] Bare drag-dropped path detection behind an opt-in flag (default off to avoid
      false-positives).

**Phase 4 — Beyond images (hooks, not built now).**
- [ ] Audio (`input_audio`) and PDF (`file`) block kinds via a `kind`-dispatched
      `to_block`; `supports_multimodal` generalized to `supports_modality(model, kind)`.
- [ ] **Image-aware input guard** — a vision-capable guard backend in
      [`app/guardrails/`](../../app/guardrails/) that inspects image content (not
      just the text part) before the agent node.
- [ ] Compaction interaction review — confirm `app/compaction/window.py` token
      accounting still holds with large image blocks in `messages` (they count
      toward the window; the `max_image_bytes` cap is the upstream guard).
```
