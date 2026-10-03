# `@` File References and Media Input Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace `/img` with inline `@path` references (fuzzy TUI picker, gitignore-aware) whose files reach the model as native media blocks or as pre-read `read_file` results, with a send-time filter that never lets media break a turn.

**Architecture:** A core parser (`ziro/io/references.py`) turns `@path` tokens into `Ref`s; `build_turn` stores media in a per-thread content-addressed store and tags the `HumanMessage`. A new `expand_refs` graph node turns non-media refs into a synthetic `read_file`/`glob_files` call pair. `agent_node` runs every outgoing message list through `prepare_for_model`, which hydrates media the model accepts and stubs the rest; a provider 400 with media retries once stubbed. `read_file` returns media as an artifact that the tool node re-attaches in one follow-up user-role message. The TUI gets an `@` mode in `CommandSuggestions` backed by `git ls-files`.

**Tech Stack:** Python 3.11, LangChain core 1.4.8 standard content blocks, LangGraph 1.2.4, Textual 8.2.8 (`textual.fuzzy.Matcher`), pathspec 1.1.1, Pillow (installed), pytest.

**Spec:** `docs/superpowers/specs/2026-10-03-at-file-references-design.md`

**Spec deltas (decided while planning, all simplifications):**
- `attach_tool_media` is not a separate graph node: the follow-up message is appended at the end of the existing `dynamic_tool_node` (same position, one less node).
- `expand_refs` does not activate the `fs` namespace (it risked binding duplicate tool names). The model loads `fs` through normal discovery if it wants more files.
- Media store is per thread (`<DATA_DIR>/media/<thread>/<sha256><ext>`), deleted with the thread. No TTL sweep (nothing can orphan except out-of-band deletes).
- `turn_notices` is reset by putting `"turn_notices": []` in each turn's invoke input, not by `expand_refs` (otherwise the first `values` snapshot replays last turn's notices).
- Token estimates: image `min(1600, ceil(w*h/750))` (1000 if dims unknown), audio flat 1500, video flat 5000, PDF `ceil(bytes/50)`. Spec's `bytes/4` wildly overcounts compressed media.
- Picker empty query (`@` alone) lists top-level entries only (no mtime sort; statting 50k files per open is too slow on Windows).
- The compaction summarizer never receives blocks (it renders a text transcript), so it gets a media description line instead of a `text_only` filter flag.

## Global Constraints

- No em-dashes in any user-facing text (notices, stubs, docs, help strings).
- Never write stdout or stderr from the graph background thread or a TUI worker thread.
- `RunnableConfig` parameters must be annotated exactly `RunnableConfig` (never `| None`) or injection silently stops.
- `mypy .` stays green; no new declared `Any` (use concrete types).
- Tests: `uv run pytest <file> -v`; never `-n auto` (max `-n 4`).
- UI snapshots regenerate on Linux/WSL only, in a `/tmp` clone (CRLF baselines fail on `/mnt/d`).
- `app/<subsystem>/` imports alias to `ziro.<subsystem>`; core code lives in `packages/ziro-core/src/ziro/`. Paths below are real file paths.
- `WORKSPACE_ROOT` is resolved at import time: tests that touch files must `monkeypatch.setattr` it in every module that imported it (`ziro.fs.tools`, `ziro.io.references`).
- Size caps default: image 4,000,000; audio 10,000,000; video 20,000,000; file 20,000,000 bytes. `max_refs_per_turn` default 20.
- Media kinds by extension: image png jpg jpeg gif webp; audio wav mp3; video mp4 webm mov; file pdf.

## Review Focus

1. A reference to a gitignored or `deny_paths` file (`@.env`, `@build/out.png`) must be refused with a notice, including media files, which never pass through `read_file`. Test: Task 3 `test_gitignored_media_refused`, `test_deny_path_refused`.
2. Switching to a text-only model on a thread that already holds images must not fail the next turn. Test: Task 8 `test_text_only_model_gets_stub_and_state_unchanged`.
3. Prose containing `@` that is not a path (`email me@x.com`, `@team please`) must be sent unchanged with no notice. Test: Task 3 `test_non_path_at_tokens_stay_literal`.
4. Picking a suggestion in the middle of a message must only replace the `@token` under the cursor, keeping the text before and after it. Test: Task 13 `test_at_completion_replaces_only_token`.
5. A turn where the agent reads two images in one parallel tool round must keep every `ToolMessage` directly after the tool-calling message, with the single media follow-up after them. Test: Task 9 `test_followup_after_all_tool_messages`.

---

## File Structure

| File | Status | Responsibility |
|---|---|---|
| `packages/ziro-core/src/ziro/io/media.py` | create | kind table, mime, skill hint, image dims, block description and stub text |
| `packages/ziro-core/src/ziro/io/media_store.py` | create | per-thread content-addressed blob store |
| `packages/ziro-core/src/ziro/io/references.py` | create | `@` parser, `--attach` resolver, `Ref` |
| `packages/ziro-core/src/ziro/io/attachments.py` | rewrite | `AttachmentConfig`, `media_block`, `build_human_message`, `build_turn` |
| `packages/ziro-core/src/ziro/io/media_filter.py` | create | `prepare_for_model`, `media_description` |
| `packages/ziro-core/src/ziro/graph/refs_node.py` | create | `expand_refs` node |
| `packages/ziro-core/src/ziro/llm/capabilities.py` | modify | `input_modalities`, session rejection map |
| `packages/ziro-core/src/ziro/llm/models.py` | modify | `CapabilitySource.input_modalities` |
| `packages/ziro-core/src/ziro/llm/providers/{openrouter,openai,anthropic}/catalog.py`, `llm/custom.py` | modify | per-provider modalities |
| `packages/ziro-core/src/ziro/fs/tools.py` | modify | public resolve + gitignore helpers, media-aware `read_file`, binary stub, `glob_files` ignore_dirs |
| `packages/ziro-core/src/ziro/graph/state.py` | modify | `is_synthetic_human`, `turn_notices`, `collect_turn_reply` |
| `packages/ziro-core/src/ziro/graph/nodes.py` | modify | filter + retry in `agent_node`, media follow-up in tool node, helper use |
| `packages/ziro-core/src/ziro/graph/graph.py` | modify | wire `expand_refs`, pass model/provider, helper use |
| `packages/ziro-core/src/ziro/compaction/{tokenizer,summarizer}.py` | modify | media token estimate, transcript description |
| `packages/ziro-core/src/ziro/runtime/runner.py` | modify | `make_human` via `build_turn`, reset notices, `-p` notices |
| `packages/ziro-core/src/ziro/queue/worker.py`, `app/main.py`, `app/commands/builtins.py` | modify | call sites, `/img` removal |
| `packages/ziro-core/src/ziro/memory/checkpointer.py` | modify | delete media with thread |
| `app/tui/path_index.py` | create | `git ls-files` path list, fallback walk, ranking |
| `app/tui/widgets.py`, `app/tui/app.py`, `app/tui/turn_stream.py` | modify | `@` picker mode, token replacement, notice events, replay |
| docs, `AGENTS.md`, skill, schemas | modify | Task 16 |

---

### Task 1: Media kinds and media store

**Files:**
- Create: `packages/ziro-core/src/ziro/io/media.py`
- Create: `packages/ziro-core/src/ziro/io/media_store.py`
- Test: `tests/test_media_store.py`

**Interfaces:**
- Produces: `Kind`, `MEDIA_KINDS: frozenset[str]`, `format_size(n: int) -> str`, `classify(path: Path) -> Kind`, `mime_of(path: Path) -> str`, `skill_hint(name: str) -> str | None`, `image_dims(path: Path) -> tuple[int, int] | None`, `describe(block: dict[str, object]) -> str`, `stub_text(block: dict[str, object], reason: str) -> str`, `is_media_block(b: object) -> bool`; `media_store.put(data: bytes, ext: str, thread_id: str) -> str`, `media_store.get(key: str) -> bytes | None`, `media_store.clear_thread(thread_id: str) -> None`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_media_store.py
"""Media kind table + per-thread content-addressed store (offline)."""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from ziro.io import media_store
from ziro.io.media import classify, describe, is_media_block, mime_of, stub_text

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(media_store, "DATA_DIR", tmp_path / "data")


def test_classify_by_extension_and_content(tmp_path: Path):
    (tmp_path / "a.PNG").write_bytes(_PNG)
    (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "c.mov").write_bytes(b"x")
    (tmp_path / "d.py").write_text("print(1)")
    (tmp_path / "e.docx").write_bytes(b"PK\x03\x04\x00\x00")
    (tmp_path / "sub").mkdir()
    assert classify(tmp_path / "a.PNG") == "image"
    assert classify(tmp_path / "b.pdf") == "file"
    assert classify(tmp_path / "c.mov") == "video"
    assert classify(tmp_path / "d.py") == "text"
    assert classify(tmp_path / "e.docx") == "binary"
    assert classify(tmp_path / "sub") == "dir"
    assert mime_of(tmp_path / "a.PNG") == "image/png"


def test_put_is_content_addressed_and_per_thread():
    k1 = media_store.put(_PNG, ".png", "t1")
    k2 = media_store.put(_PNG, ".PNG", "t1")
    k3 = media_store.put(_PNG, ".png", "t2")
    assert k1 == k2 and k1.startswith("t1/") and k1.endswith(".png")
    assert k3.startswith("t2/")
    assert media_store.get(k1) == _PNG


def test_thread_ids_with_colons_are_sanitized():
    key = media_store.put(b"x", ".wav", "job::alice::ab12")
    assert key.split("/")[0] == "job__alice__ab12"


def test_get_rejects_traversal_and_missing():
    assert media_store.get("../../etc/passwd") is None
    assert media_store.get("t1/" + "0" * 64 + ".png") is None


def test_clear_thread_removes_only_that_thread():
    k1 = media_store.put(b"a", ".png", "t1")
    k2 = media_store.put(b"b", ".png", "t2")
    media_store.clear_thread("t1")
    assert media_store.get(k1) is None
    assert media_store.get(k2) == b"b"


def test_describe_and_stub_text():
    block = {"type": "image", "ziro_media": "t/x.png", "ziro_name": "src/a.png",
             "ziro_bytes": 86_000, "ziro_dims": [1280, 720]}
    assert is_media_block(block)
    assert describe(block) == "image src/a.png: png 1280x720, 83 KB"
    assert stub_text(block, "model has no image input") == (
        "[image src/a.png: png 1280x720, 83 KB, not sent: model has no image input.]"
    )
    pdf = {"type": "file", "ziro_media": "t/y.pdf", "ziro_name": "r.pdf", "ziro_bytes": 10}
    assert stub_text(pdf, "model has no file input").endswith("Use the pdf skill to read it.]")
    assert "—" not in stub_text(pdf, "x")
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_media_store.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.io.media'`

- [ ] **Step 3: Implement `media.py`**

```python
# packages/ziro-core/src/ziro/io/media.py
"""Media kinds: which files reach a model as native content blocks, and the
text stub a block becomes when the active model cannot take it."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

Kind = Literal["text", "dir", "image", "audio", "video", "file", "binary"]

# Kinds that travel as content blocks. The name doubles as the modality name a
# provider advertises (OpenRouter ``architecture.input_modalities``).
MEDIA_KINDS: frozenset[str] = frozenset({"image", "audio", "video", "file"})

_EXT: dict[str, tuple[Kind, str]] = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".gif": ("image", "image/gif"),
    ".webp": ("image", "image/webp"),
    ".wav": ("audio", "audio/wav"),
    ".mp3": ("audio", "audio/mpeg"),
    ".mp4": ("video", "video/mp4"),
    ".webm": ("video", "video/webm"),
    ".mov": ("video", "video/quicktime"),
    ".pdf": ("file", "application/pdf"),
}

# Bundled skills that can read a format the model may not take natively.
_SKILL = {".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx", ".pptx": "pptx"}


def classify(path: Path) -> Kind:
    if path.is_dir():
        return "dir"
    hit = _EXT.get(path.suffix.lower())
    if hit:
        return hit[0]
    try:
        with path.open("rb") as fh:
            head = fh.read(1024)
    except OSError:
        return "text"  # read_file reports the real error
    return "binary" if b"\x00" in head else "text"


def mime_of(path: Path) -> str:
    return _EXT[path.suffix.lower()][1]


def skill_hint(name: str) -> str | None:
    return _SKILL.get(Path(name).suffix.lower())


def image_dims(path: Path) -> tuple[int, int] | None:
    try:
        from PIL import Image

        with Image.open(path) as im:
            return im.size
    except Exception:  # noqa: BLE001 — dims are a nicety, never fatal
        return None


def format_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n // 1024} KB"
    return f"{n / 1048576:.1f} MB"


def describe(block: dict[str, object]) -> str:
    """``image src/a.png: png 1280x720, 83 KB``"""
    kind = str(block.get("type", "media"))
    name = str(block.get("ziro_name", "?"))
    ext = Path(name).suffix.lstrip(".").lower() or kind
    size = format_size(int(str(block.get("ziro_bytes", 0))))
    dims = block.get("ziro_dims")
    if isinstance(dims, list) and len(dims) == 2:
        return f"{kind} {name}: {ext} {dims[0]}x{dims[1]}, {size}"
    return f"{kind} {name}: {ext}, {size}"


def stub_text(block: dict[str, object], reason: str) -> str:
    hint = skill_hint(str(block.get("ziro_name", "")))
    tail = f" Use the {hint} skill to read it." if hint else ""
    return f"[{describe(block)}, not sent: {reason}.{tail}]"


def is_media_block(b: object) -> bool:
    return isinstance(b, dict) and "ziro_media" in b
```

- [ ] **Step 4: Implement `media_store.py`**

```python
# packages/ziro-core/src/ziro/io/media_store.py
"""Per-thread, content-addressed media blobs.

LangGraph checkpoints the whole message list at every step, so inline base64
would be duplicated per step. State keeps only a key; ``media_filter`` reads
the bytes back right before an LLM call."""

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from ziro.core.paths import DATA_DIR

_KEY = re.compile(r"^[A-Za-z0-9_.-]+/[0-9a-f]{64}\.[a-z0-9]+$")


def media_root() -> Path:
    return DATA_DIR / "media"


def _dir_name(thread_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", thread_id) or "_"


def put(data: bytes, ext: str, thread_id: str) -> str:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{_dir_name(thread_id)}/{sha}{ext.lower()}"
    target = media_root() / key
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    return key


def get(key: str) -> bytes | None:
    if not _KEY.match(key):
        return None  # keys come from state; never follow anything path-like
    try:
        return (media_root() / key).read_bytes()
    except OSError:
        return None


def clear_thread(thread_id: str) -> None:
    shutil.rmtree(media_root() / _dir_name(thread_id), ignore_errors=True)
```

Note on `format_size`: `86_000 // 1024 == 83`, matching the test.

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/test_media_store.py -v`
Expected: PASS (6 tests)

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/io/media.py packages/ziro-core/src/ziro/io/media_store.py tests/test_media_store.py
git commit -m "feat(io): media kind table and per-thread media store"
```

---

### Task 2: `input_modalities` capability facade

**Files:**
- Modify: `packages/ziro-core/src/ziro/llm/capabilities.py` (replace `supports_multimodal`)
- Modify: `packages/ziro-core/src/ziro/llm/models.py:53` (`CapabilitySource`)
- Modify: `packages/ziro-core/src/ziro/llm/providers/openrouter/catalog.py:238-288`
- Modify: `packages/ziro-core/src/ziro/llm/providers/openai/catalog.py:104-124`
- Modify: `packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py:105-106`
- Modify: `packages/ziro-core/src/ziro/llm/custom.py:119-212,273-279`
- Modify tests: `tests/test_llm_capabilities.py`, `tests/test_openrouter_capabilities.py`, `tests/test_openai_catalog.py`, `tests/test_anthropic_catalog.py` (every `supports_multimodal` reference)
- Test: `tests/test_input_modalities.py`

**Interfaces:**
- Produces: `input_modalities(model: str | None, provider: str | None = None) -> frozenset[str] | None`; `mark_rejected(model: str, provider: str | None, kinds: set[str]) -> None`; `reset_rejections() -> None`. `CapabilitySource.input_modalities(model: str) -> frozenset[str] | None`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_input_modalities.py
from __future__ import annotations

import pytest

from ziro.llm import capabilities as caps


@pytest.fixture(autouse=True)
def _reset():
    caps.reset_rejections()
    yield
    caps.reset_rejections()


def test_anthropic_static():
    assert caps.input_modalities("claude-sonnet-5-5", "anthropic") == frozenset({"text", "image", "file"})


@pytest.mark.parametrize("model,expected", [
    ("gpt-4o", {"text", "image", "file"}),
    ("gpt-5.1-mini", {"text", "image", "file"}),
    ("gpt-4o-audio-preview", {"text", "image", "file", "audio"}),
    ("gpt-3.5-turbo", {"text"}),
])
def test_openai_heuristic(model, expected):
    assert caps.input_modalities(model, "openai") == frozenset(expected)


def test_openrouter_from_catalog(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    spec = catalog.ModelSpec(
        id="google/gemini-x", context_length=1, max_completion_tokens=1,
        supported_parameters=frozenset(), input_modalities=frozenset({"text", "image", "video"}),
    )
    monkeypatch.setattr(catalog, "get_model_spec", lambda m: spec if m == "google/gemini-x" else None)
    assert caps.input_modalities("google/gemini-x", "openrouter") == frozenset({"text", "image", "video"})
    assert caps.input_modalities("unknown/model", "openrouter") is None


def test_openrouter_image_param_implies_image(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    spec = catalog.ModelSpec(
        id="a/b", context_length=1, max_completion_tokens=1,
        supported_parameters=frozenset({"image_url"}), input_modalities=frozenset(),
    )
    monkeypatch.setattr(catalog, "get_model_spec", lambda m: spec)
    assert caps.input_modalities("a/b", "openrouter") == frozenset({"image"})


def test_custom_default_text_only_and_configurable():
    from ziro.llm.custom import CustomCapabilities
    plain = CustomCapabilities(label="x", style="openai", base_url="", headers={}, models=[])
    assert plain.input_modalities("m") == frozenset({"text"})
    vision = CustomCapabilities(label="x", style="openai", base_url="", headers={}, models=[],
                                input_modalities=["text", "image"])
    assert vision.input_modalities("m") == frozenset({"text", "image"})


def test_rejection_map_subtracts_kinds():
    caps.mark_rejected("claude-x", "anthropic", {"image"})
    assert caps.input_modalities("claude-x", "anthropic") == frozenset({"text", "file"})
    assert caps.input_modalities("claude-y", "anthropic") == frozenset({"text", "image", "file"})


def test_rejection_on_unknown_model_yields_everything_but_rejected(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    monkeypatch.setattr(catalog, "get_model_spec", lambda m: None)
    caps.mark_rejected("u/m", "openrouter", {"image", "video"})
    assert caps.input_modalities("u/m", "openrouter") == frozenset({"text", "audio", "file"})


def test_no_model_is_unknown():
    assert caps.input_modalities(None) is None
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_input_modalities.py -v`
Expected: FAIL with `AttributeError: module 'ziro.llm.capabilities' has no attribute 'reset_rejections'`

- [ ] **Step 3: Implement the facade**

In `capabilities.py`, delete `supports_multimodal` and add:

```python
_ALL_KINDS = frozenset({"text", "image", "audio", "video", "file"})
# (provider, model, kind) the provider rejected this session (400/422 with media).
_REJECTED: set[tuple[str | None, str, str]] = set()


def mark_rejected(model: str, provider: str | None, kinds: set[str]) -> None:
    for k in kinds:
        _REJECTED.add((provider, model, k))


def reset_rejections() -> None:
    _REJECTED.clear()


def input_modalities(model: str | None, provider: str | None = None) -> frozenset[str] | None:
    """Input kinds ``model`` accepts, or ``None`` when unknown (callers stay
    permissive). Kinds the provider rejected this session are subtracted."""
    if not model:
        return None
    mods = _caps(provider).input_modalities(model)
    rejected = {k for (p, m, k) in _REJECTED if p == provider and m == model}
    if rejected:
        return (mods if mods is not None else _ALL_KINDS) - rejected
    return mods
```

In `models.py` `CapabilitySource`, replace `def supports_multimodal(self, model: str) -> bool | None: ...` with `def input_modalities(self, model: str) -> frozenset[str] | None: ...`.

- [ ] **Step 4: Implement per provider**

OpenRouter `catalog.py`: replace the module function `supports_multimodal` and the class method with:

```python
def input_modalities(model: str | None) -> frozenset[str] | None:
    """Catalog ``architecture.input_modalities``; an ``image_url`` request param
    also implies image. ``None`` when the model is unknown or undescribed."""
    spec = get_model_spec(model)
    if spec is None:
        return None
    mods = set(spec.input_modalities)
    if "image_url" in spec.supported_parameters:
        mods.add("image")
    return frozenset(mods) or None
```

and in `OpenRouterCapabilities`:

```python
    def input_modalities(self, model: str) -> frozenset[str] | None:
        return input_modalities(model)
```

OpenAI `catalog.py`: replace `supports_multimodal` (function and method) with:

```python
def input_modalities(model: str) -> frozenset[str]:
    mods = {"text"}
    if model.startswith(("gpt-4o", "gpt-4.1", "gpt-5", "o3", "o4")):
        mods |= {"image", "file"}
    if "audio" in model:
        mods.add("audio")
    return frozenset(mods)
```

```python
    def input_modalities(self, model: str) -> frozenset[str] | None:
        return input_modalities(model)
```

Anthropic `catalog.py` method:

```python
    def input_modalities(self, model: str) -> frozenset[str] | None:
        return frozenset({"text", "image", "file"})
```

Custom `custom.py`: add a keyword-only `input_modalities: list[str] | None = None` to `CustomCapabilities.__init__`, store `self._modalities = frozenset(input_modalities or ["text"])`, replace `supports_multimodal` with:

```python
    def input_modalities(self, model: str) -> frozenset[str] | None:
        return self._modalities
```

and in `register_custom_providers` pass `input_modalities=cfg.get("input_modalities") or None,`. Update the class docstring: "`input_modalities` (optional list in the custom-providers file) declares what the endpoint accepts; default text only."

- [ ] **Step 5: Migrate old tests**

Run: `uv run pytest tests/test_llm_capabilities.py tests/test_openrouter_capabilities.py tests/test_openai_catalog.py tests/test_anthropic_catalog.py -v`
For each failure referencing `supports_multimodal`: rewrite the assertion to `input_modalities`. Mapping: old `True` means the result contains `"image"`; old `False` means it does not; old `None` stays `None`. Example: `assert supports_multimodal("gpt-4o") is True` becomes `assert "image" in input_modalities("gpt-4o")`. Leave `tests/test_multimodal.py` for Task 4 (deleted there).

- [ ] **Step 6: Run tests**

Run: `uv run pytest tests/test_input_modalities.py tests/test_llm_capabilities.py tests/test_openrouter_capabilities.py tests/test_openai_catalog.py tests/test_anthropic_catalog.py -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/llm tests/test_input_modalities.py tests/test_llm_capabilities.py tests/test_openrouter_capabilities.py tests/test_openai_catalog.py tests/test_anthropic_catalog.py
git commit -m "feat(llm): input_modalities capability facade with session rejection map"
```

---

### Task 3: `@` reference parser and `--attach` resolver

**Files:**
- Modify: `packages/ziro-core/src/ziro/fs/tools.py` (add public helpers next to `_resolve`)
- Create: `packages/ziro-core/src/ziro/io/references.py`
- Test: `tests/test_references.py`

**Interfaces:**
- Consumes: `classify`, `Kind` (Task 1).
- Produces: `ziro.fs.tools.resolve_project_path(path: str, cfg: FsConfig) -> tuple[Path | None, str]`, `ziro.fs.tools.is_gitignored(target: Path, cfg: FsConfig) -> bool`, `ziro.fs.tools.is_denied(target: Path, cfg: FsConfig) -> bool`; `Ref(rel: str, path: Path, kind: Kind)` frozen dataclass; `parse_refs(text: str, max_refs: int, fs_cfg: FsConfig) -> tuple[list[Ref], list[str]]`; `resolve_attach(paths: list[str], fs_cfg: FsConfig) -> tuple[list[Ref], list[str]]`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_references.py
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from ziro.fs.models import FsConfig
from ziro.io import references

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    (root / "my dir").mkdir()
    (root / "my dir" / "b.md").write_text("# b\n")
    (root / "shot.png").write_bytes(_PNG)
    (root / "build").mkdir()
    (root / "build" / "out.png").write_bytes(_PNG)
    (root / ".gitignore").write_text("build/\n")
    (root / ".env").write_text("SECRET=1\n")
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(references, "WORKSPACE_ROOT", root)
    return root


def _parse(text: str, max_refs: int = 20):
    return references.parse_refs(text, max_refs, FsConfig())


def test_basic_and_quoted(ws):
    refs, notes = _parse('see @src/a.py and @"my dir/b.md" plus @shot.png')
    assert [(r.rel, r.kind) for r in refs] == [
        ("src/a.py", "text"), ("my dir/b.md", "text"), ("shot.png", "image")]
    assert notes == []


def test_directory_ref(ws):
    refs, _ = _parse("list @src")
    assert refs[0].kind == "dir" and refs[0].rel == "src"


def test_non_path_at_tokens_stay_literal(ws):
    refs, notes = _parse("email me@x.com, @team please look at @nothing/here")
    assert refs == [] and notes == []


def test_trailing_punctuation_stripped(ws):
    refs, _ = _parse("check @src/a.py, then @shot.png.")
    assert [r.rel for r in refs] == ["src/a.py", "shot.png"]


def test_dedup(ws):
    refs, _ = _parse("@src/a.py and again @./src/a.py")
    assert len(refs) == 1


def test_cap_leaves_extra_as_text_with_notice(ws):
    refs, notes = _parse("@src/a.py @shot.png @src", max_refs=2)
    assert len(refs) == 2
    assert notes == ["1 reference(s) over the limit of 2 left as text"]


def test_escape_refused_with_notice(ws, tmp_path):
    (tmp_path / "outside.txt").write_text("no")
    refs, notes = _parse("@../outside.txt")
    assert refs == [] and "escapes project root" in notes[0]


def test_deny_path_refused(ws):
    refs, notes = _parse("@.env")
    assert refs == [] and "sensitive path" in notes[0]


def test_gitignored_media_refused(ws):
    refs, notes = _parse("@build/out.png and @build")
    assert refs == []
    assert all("gitignored" in n for n in notes) and len(notes) == 2


def test_tmp_uri_not_a_ref(ws):
    refs, notes = _parse("@tmp://x.txt")
    assert refs == [] and notes == []


def test_attach_outside_root_media_ok_text_refused(ws, tmp_path):
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    txt = tmp_path / "notes.txt"
    txt.write_text("hi")
    refs, notes = references.resolve_attach([str(img), str(txt)], FsConfig())
    assert [r.kind for r in refs] == ["image"]
    assert refs[0].rel == str(img)
    assert "media files only" in notes[0]


def test_attach_respects_deny(ws, tmp_path):
    secret = tmp_path / ".env"
    secret.write_text("x")
    refs, notes = references.resolve_attach([str(secret)], FsConfig())
    assert refs == [] and "sensitive path" in notes[0]


def test_attach_missing(ws):
    refs, notes = references.resolve_attach(["nope.png"], FsConfig())
    assert refs == [] and notes == ["--attach nope.png: file not found"]
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_references.py -v`
Expected: FAIL with `ImportError: cannot import name 'references'`

- [ ] **Step 3: Public helpers in `fs/tools.py`**

Add below `_resolve` (keep `_resolve` itself; tools keep calling it):

```python
def resolve_project_path(path: str, cfg: FsConfig) -> tuple[Path | None, str]:
    """Public, thread-free ``_resolve`` for user-initiated references: project
    confinement, deny rules, symlink resolution. ``tmp://`` is not accepted."""
    return _resolve(path, cfg)


def is_denied(target: Path, cfg: FsConfig) -> bool:
    return _denied_component(target, cfg) is not None


def is_gitignored(target: Path, cfg: FsConfig) -> bool:
    """True when ``target`` (file or directory) is gitignored. A directory is
    tested through a child path so dir-only patterns (``build/``) match."""
    if not cfg.respect_gitignore:
        return False
    oracle = _GitignoreOracle(WORKSPACE_ROOT.resolve())
    probe = target / "_" if target.is_dir() else target
    return oracle.ignored(probe)
```

- [ ] **Step 4: Implement `references.py`**

```python
# packages/ziro-core/src/ziro/io/references.py
"""``@path`` references in user input, and ``--attach`` paths.

A token counts only at the start of the input or after whitespace, and only
when it resolves to an existing project path, so prose like ``me@x.com`` or
``@team`` is left alone. Resolution reuses ``read_file``'s confinement and
deny rules, and also refuses gitignored paths (media never passes through
``read_file``, so the check has to live here too)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ziro.core.paths import WORKSPACE_ROOT
from ziro.fs.models import FsConfig
from ziro.io.media import MEDIA_KINDS, Kind, classify

_REF = re.compile(r'(?<!\S)@(?:"([^"]+)"|(\S+))')
_TRAIL = ".,;:!?)"


@dataclass(frozen=True)
class Ref:
    rel: str  # repo-relative posix path ("." for the root); as given for out-of-project --attach
    path: Path  # resolved absolute path
    kind: Kind


def _to_ref(raw: str, fs_cfg: FsConfig) -> tuple[Ref | None, str]:
    from ziro.fs.scratch import is_scratch_uri
    from ziro.fs.tools import is_gitignored, resolve_project_path

    if is_scratch_uri(raw):
        return None, ""
    target, reason = resolve_project_path(raw, fs_cfg)
    if target is None:
        return None, reason
    if not target.exists():
        return None, ""
    if is_gitignored(target, fs_cfg):
        return None, f"[refused: gitignored path: {raw}]"
    rel = target.relative_to(WORKSPACE_ROOT.resolve()).as_posix() or "."
    return Ref(rel=rel, path=target, kind=classify(target)), ""


def parse_refs(text: str, max_refs: int, fs_cfg: FsConfig) -> tuple[list[Ref], list[str]]:
    refs: list[Ref] = []
    notices: list[str] = []
    seen: set[Path] = set()
    extra = 0
    for m in _REF.finditer(text):
        raw = m.group(1) or m.group(2)
        ref, reason = _to_ref(raw, fs_cfg)
        if ref is None and not reason and m.group(2):
            stripped = raw.rstrip(_TRAIL)
            if stripped and stripped != raw:
                ref, reason = _to_ref(stripped, fs_cfg)
        if reason:
            notices.append(reason)
        if ref is None or ref.path in seen:
            continue
        if len(refs) >= max_refs:
            extra += 1
            continue
        seen.add(ref.path)
        refs.append(ref)
    if extra:
        notices.append(f"{extra} reference(s) over the limit of {max_refs} left as text")
    return refs, notices


def resolve_attach(paths: list[str], fs_cfg: FsConfig) -> tuple[list[Ref], list[str]]:
    """``--attach``: may point outside the project (explicit CLI consent), but
    deny rules still apply and only media is accepted out there (``read_file``
    is confined to the project, so a text file outside it cannot be read)."""
    from ziro.fs.tools import is_denied

    refs: list[Ref] = []
    notices: list[str] = []
    root = WORKSPACE_ROOT.resolve()
    for raw in paths:
        target = Path(raw).expanduser().resolve()
        if not target.is_file():
            notices.append(f"--attach {raw}: file not found")
            continue
        if is_denied(target, fs_cfg):
            notices.append(f"[refused: sensitive path: {raw}]")
            continue
        kind = classify(target)
        inside = target.is_relative_to(root)
        if not inside and kind not in MEDIA_KINDS:
            notices.append(
                f"--attach {raw}: outside the project, --attach takes media files only; "
                "reference project files with @path"
            )
            continue
        rel = target.relative_to(root).as_posix() if inside else raw
        refs.append(Ref(rel=rel, path=target, kind=kind))
    return refs, notices
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/test_references.py -v`
Expected: PASS (13 tests). If `test_deny_path_refused` fails, check the reason text `_resolve` returns: it is `[refused: sensitive path (matched deny rule '...'): ...]`, which contains `sensitive path`.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/fs/tools.py packages/ziro-core/src/ziro/io/references.py tests/test_references.py
git commit -m "feat(io): @path reference parser and --attach resolver"
```

---

### Task 4: Build the turn message, migrate call sites, remove `/img`

**Files:**
- Rewrite: `packages/ziro-core/src/ziro/io/attachments.py`
- Modify: `packages/ziro-core/src/ziro/core/config.py:263-272` (legacy key mapping)
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py:50,1032-1039` (`make_human`)
- Modify: `packages/ziro-core/src/ziro/queue/worker.py:193,257-260`
- Modify: `app/main.py:110,194-198,284-302`
- Modify: `app/commands/builtins.py:1-25,52-67,1295-1296`
- Modify: `app/tui/app.py:1353-1354` (drop the `img` fall-through)
- Delete: `tests/test_multimodal.py`; modify `tests/test_runner_coupling.py:85-110`, `tests/test_queue.py:211,281,560`
- Test: `tests/test_build_turn.py`

**Interfaces:**
- Consumes: `Ref`, `parse_refs`, `resolve_attach` (Task 3); `media_store.put`, `MEDIA_KINDS`, `mime_of`, `image_dims` (Task 1).
- Produces: `AttachmentConfig(enabled: bool = True, max_refs_per_turn: int = 20, max_bytes: dict[str, int])`; `media_block(path: Path, name: str, kind: str, thread_id: str, cfg: AttachmentConfig) -> tuple[dict[str, object] | None, str | None]`; `build_human_message(text: str, refs: list[Ref], cfg: AttachmentConfig, thread_id: str, notices: list[str]) -> HumanMessage`; `build_turn(text: str, attach: list[str] | None, cfg: AttachmentConfig, fs_cfg: FsConfig, thread_id: str) -> tuple[HumanMessage, list[str]]`. HumanMessage contract: `additional_kwargs["ziro_refs"]: list[{"rel": str, "kind": str}]` (non-media), `additional_kwargs["ziro_notices"]: list[str]`, media as content blocks `{"type": kind, "mime_type", "ziro_media", "ziro_name", "ziro_bytes", ["ziro_dims"], ["filename"]}` after a leading text block.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_build_turn.py
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from ziro.core.config import load_attachment_config
from ziro.fs.models import FsConfig
from ziro.io import attachments, media_store, references

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    (root / "shot.png").write_bytes(_PNG)
    (root / "doc.pdf").write_bytes(b"%PDF-1.4 tiny")
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(references, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(media_store, "DATA_DIR", tmp_path / "data")
    return root


def _turn(text, attach=None, cfg=None):
    return attachments.build_turn(text, attach, cfg or attachments.AttachmentConfig(), FsConfig(), "t1")


def test_plain_text_is_plain_string(ws):
    human, rels = _turn("hello")
    assert human.content == "hello" and human.additional_kwargs == {} and rels == []


def test_media_becomes_block_text_ref_becomes_tag(ws):
    human, rels = _turn("look @shot.png and @src/a.py and @doc.pdf")
    assert rels == ["shot.png", "src/a.py", "doc.pdf"]
    text, img, pdf = human.content
    assert text == {"type": "text", "text": "look @shot.png and @src/a.py and @doc.pdf"}
    assert img["type"] == "image" and img["mime_type"] == "image/png"
    assert img["ziro_name"] == "shot.png" and img["ziro_dims"] == [1, 1]
    assert media_store.get(img["ziro_media"]) == _PNG
    assert "base64" not in img
    assert pdf["type"] == "file" and pdf["filename"] == "doc.pdf"
    assert human.additional_kwargs["ziro_refs"] == [{"rel": "src/a.py", "kind": "text"}]


def test_oversize_media_is_a_notice(ws):
    cfg = attachments.AttachmentConfig(max_bytes={"image": 10, "audio": 1, "video": 1, "file": 1})
    human, _ = _turn("@shot.png", cfg=cfg)
    assert human.content == "@shot.png"
    assert "exceeds the 10-byte cap" in human.additional_kwargs["ziro_notices"][0]


def test_disabled_skips_media_keeps_text_refs(ws):
    human, _ = _turn("@shot.png @src/a.py", cfg=attachments.AttachmentConfig(enabled=False))
    assert human.content == "@shot.png @src/a.py"
    assert human.additional_kwargs["ziro_refs"] == [{"rel": "src/a.py", "kind": "text"}]
    assert "attachments are disabled" in human.additional_kwargs["ziro_notices"][0]


def test_attach_merges_and_dedups(ws):
    human, rels = _turn("hi @shot.png", attach=[str(ws / "shot.png")])
    assert rels == ["shot.png"]


def test_legacy_config_keys_map(tmp_path):
    cfg = load_attachment_config(data={"max_image_bytes": 123, "allowed_image_types": [".png"],
                                       "vision_unsupported_notice": "x"})
    assert cfg.max_bytes["image"] == 123 and cfg.max_bytes["video"] == 20_000_000
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_build_turn.py -v`
Expected: FAIL with `AttributeError: module 'ziro.io.attachments' has no attribute 'build_turn'`

- [ ] **Step 3: Rewrite `attachments.py`**

```python
# packages/ziro-core/src/ziro/io/attachments.py
"""Build a turn's ``HumanMessage`` from user text, ``@path`` references, and
``--attach`` paths. Shared by the TUI/``-p`` runner, the plain REPL, and the
queue worker.

Media refs become content blocks that point into ``media_store`` (bytes are
hydrated later by ``media_filter``, per model). Other refs are tagged on the
message and expanded into a ``read_file``/``glob_files`` pair by the
``expand_refs`` graph node. Capability gating does not happen here."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from langchain_core.messages import HumanMessage

from ziro.fs.models import FsConfig
from ziro.io import media_store
from ziro.io.media import MEDIA_KINDS, image_dims, mime_of
from ziro.io.references import Ref, parse_refs, resolve_attach


def _default_caps() -> dict[str, int]:
    return {"image": 4_000_000, "audio": 10_000_000, "video": 20_000_000, "file": 20_000_000}


@dataclass
class AttachmentConfig:
    """Loaded from ``attachment_policy.yaml``."""

    enabled: bool = True
    max_refs_per_turn: int = 20
    max_bytes: dict[str, int] = field(default_factory=_default_caps)  # raw bytes, before encoding


def media_block(
    path: Path, name: str, kind: str, thread_id: str, cfg: AttachmentConfig
) -> tuple[dict[str, object] | None, str | None]:
    """Store one media file and return its content block, or a notice."""
    cap = cfg.max_bytes.get(kind, 0)
    try:
        size = path.stat().st_size
        if size > cap:
            return None, f"{kind} {name} not attached: {size} bytes exceeds the {cap}-byte cap"
        data = path.read_bytes()
    except OSError as exc:
        return None, f"{name} not attached: {exc.strerror or exc}"
    block: dict[str, object] = {
        "type": kind,
        "mime_type": mime_of(path),
        "ziro_media": media_store.put(data, path.suffix, thread_id),
        "ziro_name": name,
        "ziro_bytes": size,
    }
    if kind == "file":
        block["filename"] = path.name  # OpenAI rejects file blocks without one
    if kind == "image" and (dims := image_dims(path)):
        block["ziro_dims"] = list(dims)
    return block, None


def build_human_message(
    text: str, refs: list[Ref], cfg: AttachmentConfig, thread_id: str, notices: list[str]
) -> HumanMessage:
    notes = list(notices)
    blocks: list[dict[str, object]] = []
    others: list[dict[str, str]] = []
    for ref in refs:
        if ref.kind not in MEDIA_KINDS:
            others.append({"rel": ref.rel, "kind": ref.kind})
            continue
        if not cfg.enabled:
            notes.append(f"{ref.rel} not attached: attachments are disabled for this agent")
            continue
        block, note = media_block(ref.path, ref.rel, ref.kind, thread_id, cfg)
        if block is not None:
            blocks.append(block)
        if note:
            notes.append(note)
    kwargs: dict[str, object] = {}
    if others:
        kwargs["ziro_refs"] = others
    if notes:
        kwargs["ziro_notices"] = notes
    if not blocks:
        return HumanMessage(content=text, additional_kwargs=kwargs)
    content: list[str | dict[str, object]] = [{"type": "text", "text": text}, *blocks]
    return HumanMessage(content=content, additional_kwargs=kwargs)


def build_turn(
    text: str,
    attach: list[str] | None,
    cfg: AttachmentConfig,
    fs_cfg: FsConfig,
    thread_id: str,
) -> tuple[HumanMessage, list[str]]:
    """The one entry point every front-end uses. Returns the message and the
    referenced paths (for display)."""
    refs, notes = parse_refs(text, cfg.max_refs_per_turn, fs_cfg)
    arefs, anotes = resolve_attach(attach or [], fs_cfg)
    seen = {r.path for r in refs}
    refs += [r for r in arefs if r.path not in seen]
    human = build_human_message(text, refs, cfg, thread_id, notes + anotes)
    return human, [r.rel for r in refs]
```

- [ ] **Step 4: Legacy key mapping in the loader**

In `core/config.py` `load_attachment_config`, replace the last line with:

```python
    if data is None:
        return AttachmentConfig()
    data = dict(data)
    # Pre-@ keys: fold the image cap into max_bytes, drop the retired notices.
    legacy_cap = data.pop("max_image_bytes", None)
    for retired in ("allowed_image_types", "vision_unsupported_notice",
                    "oversize_notice", "unreadable_notice"):
        data.pop(retired, None)
    cfg = AttachmentConfig(**data)
    if legacy_cap is not None:
        cfg.max_bytes = {**cfg.max_bytes, "image": int(legacy_cap)}
    return cfg
```

Update the docstring: "a missing file yields library defaults (feature on, per-kind caps)".

- [ ] **Step 5: Migrate call sites**

`runner.py`: replace the import on line 50 with `from ziro.io.attachments import build_turn` and the body of `make_human`:

```python
    def make_human(self, raw_text: str, attach: list[str] | None):
        """The turn's HumanMessage: ``@path`` refs plus ``--attach`` paths."""
        return build_turn(raw_text, attach, self.attach_cfg, self.fs_cfg, self.thread_id)
```

`queue/worker.py`: replace the import (line 193) with `from ziro.io.attachments import build_turn` and lines 257-260 with:

```python
            human, _ = build_turn(
                job.message, None, profile.load_attachment_config(),
                profile.load_fs_config(), job.thread_id,
            )
```

`app/main.py`: replace the import (line 110) with `from ziro.io.attachments import build_turn`; delete the `/img` banner lines 194-198; replace lines 284-302 (from `# F04: build ...` through the `img_count` print) with:

```python
                    if not user_input.strip() and not attach:
                        return False
                    assert session.attach_cfg is not None  # set by rebuild_for_agent
                    human, _refs = build_turn(
                        user_input, attach, session.attach_cfg,
                        session.profile.load_fs_config(), session.thread_id,
                    )
                    attach = None  # one-shot --attach applies to the first turn only
```

`app/commands/builtins.py`: remove the `ziro.io.attachments` import (line 21), replace `_img` with:

```python
def _img_removed(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/img was replaced by inline @path references."""
    console.print("[yellow]/img was removed: reference files inline with @path[/yellow]")
    return CommandResult()
```

and the registration (1295-1296) with:

```python
        Command("img", "Removed: reference files inline with @path.", _img_removed,
                usage="/img", interactive_only=True, category="tools"),
```

Update the module docstring line 5 to drop "`/img` queues a built turn on". In `app/tui/app.py` delete the two lines `if name == "img":` / `return False  # fall through ...` (1353-1354) so `/img` reaches the registry command. Fix the `_handle_command` docstring "(e.g. /img, or an unknown ...)" to "(e.g. an unknown ...)".

`app/cli/chat_once.py:184` and `app/main.py:724` help text: `"Path to a media file to attach (repeatable; may be outside the project)."`

- [ ] **Step 6: Fix dependent tests**

- Delete `tests/test_multimodal.py` (every function it covers is replaced; its coverage moves to Tasks 1-4 and 8).
- `tests/test_runner_coupling.py`: the test that patches `ziro.runtime.runner.build_human_message` asserted the provider reached the builder. Gating moved to the send-time filter, so delete that test function (lines ~85-110) and its docstring reference.
- `tests/test_queue.py:211,281,560`: replace each pair of `monkeypatch.setattr(attach_mod, "parse_attachments", ...)` / `build_human_message` lines with
  `monkeypatch.setattr(attach_mod, "build_turn", lambda m, a, c, f, t: (HumanMessage(content=m), []))` and import `HumanMessage` from `langchain_core.messages` if absent.

Run: `uv run pytest tests/test_build_turn.py tests/test_queue.py tests/test_runner_coupling.py tests/test_runner_injection.py -v`
Expected: PASS

- [ ] **Step 7: Grep for leftovers**

Run: `git grep -n "parse_attachments\|supports_multimodal\|to_image_block\|max_image_bytes\|/img " -- ':!docs/superpowers' ':!docs/planning' ':!ROADMAP.md'`
Expected: only doc hits (handled in Task 16) and `.claude/skills` hits (Task 16). No Python hits.

- [ ] **Step 8: Commit**

```bash
git add -A packages/ziro-core/src/ziro/io packages/ziro-core/src/ziro/core/config.py packages/ziro-core/src/ziro/runtime/runner.py packages/ziro-core/src/ziro/queue/worker.py app tests
git commit -m "feat(io): build turns from @path refs; remove /img"
```

---

### Task 5: Synthetic user-message helper

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/state.py:77-115`
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py:209-230` (`tool_round_count`)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py:177-195` (`_empty_reply_streak`)
- Test: `tests/test_synthetic_human.py`

**Interfaces:**
- Produces: `ziro.graph.state.is_synthetic_human(m: object) -> bool`; tag constants `MEDIA_FOLLOWUP = "ziro_media_followup"`, `REF_INLINE = "ziro_ref_inline"`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_synthetic_human.py
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.graph.nodes import tool_round_count
from ziro.graph.state import MEDIA_FOLLOWUP, collect_turn_reply, is_synthetic_human


def test_tags_are_synthetic():
    for tag in ("reprompt_nudge", "budget_nudge", MEDIA_FOLLOWUP, "ziro_ref_inline"):
        assert is_synthetic_human(HumanMessage(content="x", additional_kwargs={tag: True}))
    assert not is_synthetic_human(HumanMessage(content="real"))
    assert not is_synthetic_human(AIMessage(content="x"))


def test_collect_turn_reply_spans_media_followup():
    msgs = [
        HumanMessage(content="look at it"),
        AIMessage(content="Reading the image.", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}]),
        ToolMessage("[image a.png ... attached below]", tool_call_id="1"),
        HumanMessage(content=[{"type": "text", "text": "media"}], additional_kwargs={MEDIA_FOLLOWUP: True}),
        AIMessage(content="It is a cat."),
    ]
    assert collect_turn_reply(msgs) == "Reading the image.\n\nIt is a cat."


def test_tool_round_count_skips_followup():
    msgs = [
        HumanMessage(content="go"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}]),
        ToolMessage("x", tool_call_id="1"),
        HumanMessage(content="m", additional_kwargs={MEDIA_FOLLOWUP: True}),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "2"}]),
    ]
    assert tool_round_count(msgs) == 2
```

Check how `collect_turn_reply` joins parts before asserting: read `graph/state.py` lines 100-115. If it joins with something other than `"\n\n"`, change the expected string in the test to match the existing join.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_synthetic_human.py -v`
Expected: FAIL with `ImportError: cannot import name 'MEDIA_FOLLOWUP'`

- [ ] **Step 3: Implement**

In `graph/state.py`, above `collect_turn_reply`:

```python
MEDIA_FOLLOWUP = "ziro_media_followup"  # media a tool returned, re-attached user-side
REF_INLINE = "ziro_ref_inline"  # @refs inlined for an agent without fs tools
_SYNTHETIC_HUMAN_TAGS = ("reprompt_nudge", "budget_nudge", MEDIA_FOLLOWUP, REF_INLINE)


def is_synthetic_human(m: object) -> bool:
    """A user-role message the graph injected, not something the user typed.
    Every "latest real user message" scan must skip these."""
    if getattr(m, "type", None) != "human":
        return False
    ak = getattr(m, "additional_kwargs", None) or {}
    return any(ak.get(t) for t in _SYNTHETIC_HUMAN_TAGS)
```

In `collect_turn_reply`, change `if isinstance(messages[i], HumanMessage):` to `if isinstance(messages[i], HumanMessage) and not is_synthetic_human(messages[i]):`.

In `nodes.py` `tool_round_count`, replace the two-line tag check with `if is_synthetic_human(m): continue` (import from `ziro.graph.state`). In `graph.py` `_empty_reply_streak`, replace `if (getattr(m, "additional_kwargs", None) or {}).get("reprompt_nudge"):` with `if is_synthetic_human(m):`.

- [ ] **Step 4: Audit remaining scans**

Run: `git grep -n "isinstance([a-z_\[\]]*, HumanMessage)\|type\", None) == \"human\"\|\.type == \"human\"" -- packages/ziro-core/src app`
For each hit that searches for "the last/latest user message" or a turn boundary, add `and not is_synthetic_human(x)`. Hits that only render or count messages need no change. Record each decision in the commit message body (file:line, changed or not, why).

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/test_synthetic_human.py tests/test_graph*.py tests/test_nodes*.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/graph tests/test_synthetic_human.py
git commit -m "refactor(graph): is_synthetic_human for every turn-boundary scan"
```

---

### Task 6: `turn_notices` channel

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/state.py:118` (`AgentState`)
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnResult`, `run_turn` invoke input, `print_once`)
- Modify: `app/tui/turn_stream.py` (`StreamEvent.kind`, `on_state`)
- Modify: `app/tui/app.py:~2410` (`_dispatch_stream_event`)
- Modify: `app/main.py` (REPL invoke input + print after turn), `packages/ziro-core/src/ziro/queue/worker.py:263`
- Test: `tests/test_turn_notices.py`

**Interfaces:**
- Produces: `AgentState["turn_notices"]: list[str]` (last-write-wins; writers return `state.get("turn_notices", []) + new`); `TurnResult.notices: list[str]` and `to_json()["notices"]`; `StreamEvent(kind="notice", text=...)`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_turn_notices.py
from app.tui.turn_stream import TurnStream
from ziro.runtime.runner import TurnResult


def test_turn_stream_emits_each_notice_once():
    ts = TurnStream()
    ev1 = ts.on_state({"messages": [], "turn_notices": ["attached: a.py"]})
    ev2 = ts.on_state({"messages": [], "turn_notices": ["attached: a.py", "model rejected media; sent as text"]})
    assert [e.text for e in ev1 if e.kind == "notice"] == ["attached: a.py"]
    assert [e.text for e in ev2 if e.kind == "notice"] == ["model rejected media; sent as text"]


def test_turn_result_json_has_notices():
    r = TurnResult(thread_id="t", agent_id="a", reply="ok", notices=["attached: a.py"])
    assert r.to_json()["notices"] == ["attached: a.py"]
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_turn_notices.py -v`
Expected: FAIL with `TypeError: TurnResult.__init__() got an unexpected keyword argument 'notices'`

- [ ] **Step 3: Implement**

`AgentState`: add after `subagent_runs`:

```python
    # @refs / media: user-visible notices for THIS turn (attached files, refusals,
    # stubs, media retries). Reset by each turn's invoke input; writers append by
    # returning the old list plus theirs. The TUI renders new entries from
    # `values` snapshots; -p prints them to stderr.
    turn_notices: list[str]
```

`TurnResult`: add field `notices: list[str] = field(default_factory=list)` and `"notices": self.notices,` at the end of `to_json` (keys are append-only). Where `run_turn` constructs `TurnResult(...)` from the final graph result, pass `notices=list(final.get("turn_notices") or [])` (use the local name the method already gives the final state dict). Where `run_turn` builds the invoke input `{"messages": [human]}`, make it `{"messages": [human], "turn_notices": []}`.

`print_once`: after `turns = [res, ...]`, add:

```python
    for t in turns:
        for n in t.notices:
            print(f"[ziro] {n}", file=sys.stderr)
```

and set `out["notices"] = [n for t in turns for n in t.notices]` next to `out["reply"]`. (`print_once` runs on the main thread after the turn, not the graph thread.)

`turn_stream.py`: extend the `kind` comment with `| "notice"`; in `TurnStream.__init__` add `self._notices_seen = 0`; at the start of `on_state` add:

```python
        out_notices: list[StreamEvent] = []
        notices = values.get("turn_notices") or []
        if len(notices) > self._notices_seen:
            out_notices = [StreamEvent(kind="notice", text=n) for n in notices[self._notices_seen:]]
            self._notices_seen = len(notices)
```

and prepend `out_notices` to whatever list `on_state` returns (read the method; it returns a `list[StreamEvent]`).

`app.py` `_dispatch_stream_event`: add a branch

```python
        if se.kind == "notice":
            log.write(f"[dim]{markup_escape(se.text)}[/dim]")
            return
```

REPL `app/main.py`: where it invokes the graph with `{"messages": [human]}`, add `"turn_notices": []`; after the turn result is obtained, `for n in result.get("turn_notices") or []: console.print(f"[dim]{n}[/dim]", markup=False)`. Worker: add `"turn_notices": []` to `invoke_input` and include `result.get("turn_notices")` in the job's stored result dict under `"notices"`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_turn_notices.py tests/test_turn_stream*.py tests/test_tui.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/state.py packages/ziro-core/src/ziro/runtime/runner.py packages/ziro-core/src/ziro/queue/worker.py app tests/test_turn_notices.py
git commit -m "feat(graph): per-turn notices surfaced in TUI, -p, REPL, jobs"
```

---

### Task 7: `expand_refs` node

**Files:**
- Create: `packages/ziro-core/src/ziro/graph/refs_node.py`
- Modify: `packages/ziro-core/src/ziro/graph/graph.py:475-492`
- Test: `tests/test_expand_refs.py`

**Interfaces:**
- Consumes: `ziro_refs`, `ziro_notices` tags (Task 4); `is_synthetic_human`, `REF_INLINE` (Task 5); `turn_notices` (Task 6); `make_fs_tools(cfg)` from `ziro.fs.tools`; `ziro.permissions.policy.evaluate`.
- Produces: `make_expand_refs_node(registry: ToolRegistry, fs_cfg: FsConfig, permission_policy: PermissionPolicy | None) -> Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]]`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_expand_refs.py
from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.fs.models import FsConfig
from ziro.graph.refs_node import make_expand_refs_node
from ziro.graph.state import REF_INLINE


class _Reg:
    def __init__(self, names): self._names = set(names)
    def get(self, names): return [object() for n in names if n in self._names]


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", root)
    return root


def _human(refs, notices=None, content="see @src/a.py @src"):
    ak = {"ziro_refs": refs}
    if notices:
        ak["ziro_notices"] = notices
    return HumanMessage(content=content, additional_kwargs=ak, id="h1")


async def _run(node, msgs):
    return await node({"messages": msgs, "turn_notices": []}, {"configurable": {"thread_id": "t1"}})


async def test_text_and_dir_become_one_tool_call_pair(ws):
    node = make_expand_refs_node(_Reg({"fs:read_file", "fs:glob_files"}), FsConfig(), None)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}, {"rel": "src", "kind": "dir"}])])
    marked, ai, t1, t2 = out["messages"]
    assert marked.id == "h1" and marked.additional_kwargs["ziro_refs_expanded"] is True
    assert isinstance(ai, AIMessage) and [c["name"] for c in ai.tool_calls] == ["read_file", "glob_files"]
    assert isinstance(t1, ToolMessage) and "1\tx = 1" in t1.content
    assert t1.tool_call_id == ai.tool_calls[0]["id"]
    assert "src/a.py" in t2.content
    assert out["turn_notices"] == ["attached: src/a.py, src"]


async def test_idempotent(ws):
    node = make_expand_refs_node(_Reg({"fs:read_file"}), FsConfig(), None)
    h = _human([{"rel": "src/a.py", "kind": "text"}])
    h.additional_kwargs["ziro_refs_expanded"] = True
    assert await _run(node, [h]) == {}


async def test_plain_turn_is_noop(ws):
    node = make_expand_refs_node(_Reg({"fs:read_file"}), FsConfig(), None)
    assert await _run(node, [HumanMessage(content="hi")]) == {}


async def test_no_fs_tools_inlines(ws):
    node = make_expand_refs_node(_Reg(set()), FsConfig(), None)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}])])
    _marked, inline = out["messages"]
    assert inline.additional_kwargs[REF_INLINE] is True
    assert "Contents of @src/a.py" in inline.content and "x = 1" in inline.content


async def test_denied_permission_refuses(ws):
    from ziro.permissions.models import PermissionPolicy
    policy = PermissionPolicy(enabled=True, deny=["fs:read_file"])
    node = make_expand_refs_node(_Reg({"fs:read_file"}), FsConfig(), policy)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}])])
    assert len(out["messages"]) == 1
    assert out["turn_notices"] == ["src/a.py not read: read_file is denied for this agent"]


async def test_media_names_and_parse_notices_reported(ws):
    node = make_expand_refs_node(_Reg({"fs:read_file"}), FsConfig(), None)
    h = HumanMessage(
        content=[{"type": "text", "text": "x"},
                 {"type": "image", "ziro_media": "t/k.png", "ziro_name": "shot.png"}],
        additional_kwargs={"ziro_notices": ["[refused: gitignored path: build/x]"]}, id="h1")
    out = await _run(node, [h])
    assert out["turn_notices"] == ["attached: shot.png", "[refused: gitignored path: build/x]"]
```

Before writing `test_denied_permission_refuses`, open `packages/ziro-core/src/ziro/permissions/models.py` and use the real `PermissionPolicy` field names for "enabled" and the deny list; adjust the constructor call to match.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_expand_refs.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.graph.refs_node'`

- [ ] **Step 3: Implement the node**

```python
# packages/ziro-core/src/ziro/graph/refs_node.py
"""``expand_refs``: turn the latest user message's non-media ``@`` refs into a
synthetic ``read_file`` / ``glob_files`` call pair before the model's first
step, so the model sees the files exactly as if it had read them itself (same
confinement, deny, gitignore, size caps, truncation notes).

User-initiated, so no HITL prompt and no tool hooks; a ``deny`` permission
still refuses. An agent without ``fs`` tools gets the same text inlined in a
tagged user-role message (a tool call to an unbound tool breaks Anthropic)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ziro.fs.models import FsConfig
from ziro.graph.state import REF_INLINE, AgentState, is_synthetic_human
from ziro.io.media import is_media_block
from ziro.permissions.models import PermissionPolicy
from ziro.tools.registry import ToolRegistry

ExpandRefsNode = Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]]


class _Call(TypedDict):
    name: str
    args: dict[str, str]
    id: str
    type: str


def _denied(policy: PermissionPolicy | None, qname: str) -> bool:
    if policy is None:
        return False
    from ziro.permissions.policy import evaluate

    return evaluate(policy, qname, "local", set(), set()).action == "deny"


def _tool_args(ref: dict[str, str]) -> tuple[str, dict[str, str]]:
    if ref["kind"] == "dir":
        return "glob_files", {"pattern": "**/*", "path": ref["rel"]}
    return "read_file", {"path": ref["rel"]}


def make_expand_refs_node(
    registry: ToolRegistry, fs_cfg: FsConfig, permission_policy: PermissionPolicy | None
) -> ExpandRefsNode:
    from ziro.fs.tools import make_fs_tools

    fs_tools: dict[str, BaseTool] = {t.name: t for t in make_fs_tools(fs_cfg)}
    bound = bool(registry.get(["fs:read_file"]))

    async def expand_refs(state: AgentState, config: RunnableConfig) -> dict[str, object]:
        human = next(
            (m for m in reversed(state["messages"])
             if getattr(m, "type", None) == "human" and not is_synthetic_human(m)),
            None,
        )
        if human is None:
            return {}
        ak = human.additional_kwargs or {}
        if ak.get("ziro_refs_expanded"):
            return {}
        refs: list[dict[str, str]] = list(ak.get("ziro_refs") or [])
        parse_notices: list[str] = list(ak.get("ziro_notices") or [])
        media = [str(b["ziro_name"]) for b in human.content if is_media_block(b)] \
            if isinstance(human.content, list) else []
        if not refs and not parse_notices and not media:
            return {}

        notices: list[str] = []
        calls: list[_Call] = []
        for ref in refs:
            name, args = _tool_args(ref)
            if _denied(permission_policy, f"fs:{name}"):
                notices.append(f"{ref['rel']} not read: {name} is denied for this agent")
                continue
            calls.append({"name": name, "args": args, "id": f"ref_{uuid.uuid4().hex[:12]}",
                          "type": "tool_call"})

        out: list[BaseMessage] = [
            human.model_copy(update={"additional_kwargs": {**ak, "ziro_refs_expanded": True}})
        ]
        results: list[str] = []
        for call in calls:
            res = await fs_tools[call["name"]].ainvoke(dict(call), config)
            results.append(str(res.content if isinstance(res, ToolMessage) else res))
        if calls and bound:
            out.append(AIMessage(content="", tool_calls=[dict(c) for c in calls]))
            out += [ToolMessage(r, tool_call_id=c["id"], name=c["name"])
                    for c, r in zip(calls, results)]
        elif calls:
            body = "\n\n".join(f"Contents of @{c['args']['path']}:\n{r}"
                               for c, r in zip(calls, results))
            out.append(HumanMessage(content=body, additional_kwargs={REF_INLINE: True}))

        names = [c["args"]["path"] for c in calls] + media
        head = [f"attached: {', '.join(names)}"] if names else []
        return {
            "messages": out,
            "turn_notices": list(state.get("turn_notices") or []) + head + notices + parse_notices,
        }

    return expand_refs
```

Run `uv run mypy packages/ziro-core/src/ziro/graph/refs_node.py`; expected clean. If mypy rejects `tool_calls=[dict(c) ...]` against LangChain's `ToolCall` TypedDict, build `ToolCall(name=..., args=..., id=..., type="tool_call")` from `langchain_core.messages.tool` instead.

Note `glob_files` already returns `src/a.py` style lines, so the dir test's `"src/a.py" in t2.content` holds. The marked HumanMessage keeps `id="h1"`, so `add_messages` replaces it in place rather than appending.

- [ ] **Step 4: Wire into the graph**

In `graph.py`, after `entry_target = ...` (line 478) and the compaction block, add:

```python
    # @refs: expand non-media references into a read_file/glob_files pair before
    # the first model call. A no-op on ordinary turns (no ziro_refs tag).
    from ziro.graph.refs_node import make_expand_refs_node

    graph.add_node(
        "expand_refs",
        make_expand_refs_node(registry, profile.load_fs_config(), permission_policy),
    )
    graph.add_edge("expand_refs", entry_target)
    entry_target = "expand_refs"
```

`permission_policy` must be the same object `build_graph` already passes to `make_dynamic_tool_node`; use that local's real name (read `graph.py` around line 430). The existing START / input_guard wiring below already routes to `entry_target`.

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/test_expand_refs.py tests/test_graph*.py tests/test_show_graph*.py -v`
Expected: PASS. If a graph-shape/snapshot test lists nodes, add `expand_refs` to its expected list.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/graph tests/test_expand_refs.py
git commit -m "feat(graph): expand_refs pre-reads @refs as a synthetic tool round"
```

---

### Task 8: Send-time media filter and provider-rejection retry

**Files:**
- Create: `packages/ziro-core/src/ziro/io/media_filter.py`
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py:233-244,478-520,~540` (`make_agent_node` signature, invoke loop, return)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py` (pass `model=model, provider=provider` to `make_agent_node`)
- Modify: `packages/ziro-core/src/ziro/compaction/summarizer.py:40-54`
- Test: `tests/test_media_filter.py`

**Interfaces:**
- Consumes: `media_store.get`, `describe`, `stub_text`, `is_media_block` (Task 1); `input_modalities`, `mark_rejected` (Task 2).
- Produces: `prepare_for_model(messages: list[BaseMessage], model: str | None, provider: str | None) -> tuple[list[BaseMessage], set[str]]` (second value: kinds actually hydrated); `media_description(content: object) -> str`; `make_agent_node(..., model: str | None = None, provider: str | None = None)`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_media_filter.py
from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage

from ziro.io import media_store
from ziro.io.media_filter import media_description, prepare_for_model
from ziro.llm import capabilities as caps


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(media_store, "DATA_DIR", tmp_path)
    caps.reset_rejections()


def _msg(kind="image", key=None, name="a.png"):
    key = key or media_store.put(b"BYTES", "." + name.rsplit(".", 1)[1], "t")
    return HumanMessage(content=[
        {"type": "text", "text": "look"},
        {"type": kind, "mime_type": "image/png", "ziro_media": key, "ziro_name": name, "ziro_bytes": 5},
    ])


def _mods(monkeypatch, mods):
    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p: mods)


def test_accepted_is_hydrated_without_ziro_keys(monkeypatch):
    _mods(monkeypatch, frozenset({"text", "image"}))
    out, sent = prepare_for_model([_msg()], "m", "anthropic")
    block = out[0].content[1]
    assert block == {"type": "image", "mime_type": "image/png", "base64": "QllURVM="}
    assert sent == {"image"}


def test_text_only_model_gets_stub_and_state_unchanged(monkeypatch):
    _mods(monkeypatch, frozenset({"text"}))
    original = _msg()
    out, sent = prepare_for_model([original], "m", "openai")
    assert out[0].content[1] == {"type": "text",
                                 "text": "[image a.png: png, 5 B, not sent: model has no image input.]"}
    assert sent == set()
    assert "ziro_media" in original.content[1]  # state copy untouched


def test_unknown_capability_is_permissive(monkeypatch):
    _mods(monkeypatch, None)
    out, sent = prepare_for_model([_msg()], "m", "openrouter")
    assert out[0].content[1]["base64"] and sent == {"image"}


def test_missing_blob_stub(monkeypatch):
    _mods(monkeypatch, None)
    out, _ = prepare_for_model([_msg(key="t/" + "0" * 64 + ".png")], "m", "openai")
    assert out[0].content[1]["text"] == "[image a.png: png, 5 B, no longer available]"


def test_openrouter_video_becomes_video_url(monkeypatch):
    _mods(monkeypatch, frozenset({"text", "video"}))
    out, _ = prepare_for_model([_msg(kind="video", name="clip.mp4")], "m", "openrouter")
    assert out[0].content[1]["type"] == "video_url"
    assert out[0].content[1]["video_url"]["url"].startswith("data:image/png;base64,")


def test_video_elsewhere_is_stubbed(monkeypatch):
    _mods(monkeypatch, None)
    out, sent = prepare_for_model([_msg(kind="video", name="clip.mp4")], "m", "openai")
    assert "not sent: this provider has no video input" in out[0].content[1]["text"]
    assert sent == set()


def test_plain_messages_pass_through_identically(monkeypatch):
    _mods(monkeypatch, None)
    m = HumanMessage(content="hi")
    out, _ = prepare_for_model([m], "m", None)
    assert out[0] is m


def test_media_description():
    assert media_description(_msg().content) == "[image a.png: png, 5 B]"
```

The provider-name check uses the `provider` argument as given, falling back to the registry default when `None`; `"openrouter"` in the tests is passed explicitly.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_media_filter.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.io.media_filter'`

- [ ] **Step 3: Implement the filter**

```python
# packages/ziro-core/src/ziro/io/media_filter.py
"""Right before an LLM call: hydrate media blocks the active model accepts and
replace the rest with text stubs. Works on a copy; state keeps the originals,
so switching models re-filters the whole history (a text-only model sees
stubs, a vision model sees the images again)."""

from __future__ import annotations

import base64

from langchain_core.messages import BaseMessage

from ziro.io import media_store
from ziro.io.media import describe, is_media_block, stub_text
from ziro.llm.capabilities import input_modalities


def _provider_name(provider: str | None) -> str:
    if provider:
        return provider
    from ziro.llm.registry import get_provider

    return get_provider(None).name


def _prepare(block: dict[str, object], mods: frozenset[str] | None, openrouter: bool,
             sent: set[str]) -> dict[str, object]:
    kind = str(block["type"])
    if mods is not None and kind not in mods:
        return {"type": "text", "text": stub_text(block, f"model has no {kind} input")}
    if kind == "video" and not openrouter:
        return {"type": "text", "text": stub_text(block, "this provider has no video input")}
    data = media_store.get(str(block["ziro_media"]))
    if data is None:
        return {"type": "text", "text": f"[{describe(block)}, no longer available]"}
    b64 = base64.b64encode(data).decode("ascii")
    sent.add(kind)
    if kind == "video":  # OpenRouter's own block; ChatOpenAI passes unknown types through
        return {"type": "video_url", "video_url": {"url": f"data:{block['mime_type']};base64,{b64}"}}
    out = {k: v for k, v in block.items() if not k.startswith("ziro_")}
    out["base64"] = b64
    return out


def prepare_for_model(
    messages: list[BaseMessage], model: str | None, provider: str | None
) -> tuple[list[BaseMessage], set[str]]:
    sent: set[str] = set()
    if not any(isinstance(m.content, list) and any(is_media_block(b) for b in m.content)
               for m in messages):
        return messages, sent
    mods = input_modalities(model, provider)
    openrouter = _provider_name(provider) == "openrouter"
    out: list[BaseMessage] = []
    for m in messages:
        if not (isinstance(m.content, list) and any(is_media_block(b) for b in m.content)):
            out.append(m)
            continue
        content = [_prepare(b, mods, openrouter, sent) if is_media_block(b) else b
                   for b in m.content if isinstance(b, (str, dict))]
        out.append(m.model_copy(update={"content": content}))
    return out, sent


def media_description(content: object) -> str:
    """One line per media block, for text-only renderings (summarizer, logs)."""
    if not isinstance(content, list):
        return ""
    return "\n".join(f"[{describe(b)}]" for b in content if is_media_block(b))
```

Check the registry's provider object has a `.name` (it is a `ProviderSpec`, which has `name`).

- [ ] **Step 4: Wire into `agent_node` with the rejection retry**

`make_agent_node` gains keyword params `model: str | None = None, provider: str | None = None` (append after `hard_budget`). `build_graph` passes `model=model, provider=provider` (it already has both locals; they are passed to `_build_compaction_node`).

Add near the top of `nodes.py`:

```python
def _is_bad_request(exc: Exception) -> bool:
    """HTTP 400/422 from the openai / anthropic SDKs or raw httpx."""
    code = getattr(exc, "status_code", None)
    if code is None:
        code = getattr(getattr(exc, "response", None), "status_code", None)
    return code in (400, 422)
```

In `agent_node`, right after `clean_messages = _pair_tool_calls(clean_messages)`:

```python
        raw_messages = clean_messages
        clean_messages, sent_kinds = prepare_for_model(raw_messages, model, provider)
        media_notices: list[str] = []
```

Replace `response = llm_with_tools.invoke([system] + clean_messages, config)` inside the attempt loop with:

```python
            try:
                response = llm_with_tools.invoke([system] + clean_messages, config)
            except Exception as exc:
                # Unknown capability was permissive; the provider said no. Remember
                # it for the session and resend the same turn with media stubbed.
                if not (sent_kinds and _is_bad_request(exc)):
                    raise
                logger.warning("provider rejected media {}: {}", sorted(sent_kinds), exc)
                mark_rejected(model or "", provider, sent_kinds)
                clean_messages, sent_kinds = prepare_for_model(raw_messages, model, provider)
                media_notices.append("model rejected media; sent as text")
                response = llm_with_tools.invoke([system] + clean_messages, config)
```

Change the final `return {"messages": [response]}` (and the fallback `return` 8 lines above it) to include notices when present:

```python
        update: dict[str, object] = {"messages": [response]}
        if media_notices:
            update["turn_notices"] = list(state.get("turn_notices") or []) + media_notices
        return update
```

Imports at the top of `nodes.py`: `from ziro.io.media_filter import prepare_for_model` and `from ziro.llm.capabilities import mark_rejected`.

- [ ] **Step 5: Agent-node tests**

Append to `tests/test_media_filter.py`:

```python
def _node(llm, model="m", provider="openai"):
    from ziro.graph.nodes import make_agent_node
    from ziro.spec import AgentSpec
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.tools.registry import ToolRegistry
    from langgraph.store.memory import InMemoryStore
    return make_agent_node(llm, ToolRegistry(), [], [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")),
                           model=model, provider=provider)


class _BadRequest(Exception):
    status_code = 400


class _UnknownCaps:
    def input_modalities(self, model):
        return None


def test_agent_node_retries_stubbed_on_400(monkeypatch):
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    # Real facade (so mark_rejected takes effect), provider source says "unknown".
    monkeypatch.setattr(caps, "_caps", lambda p: _UnknownCaps())
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = [_BadRequest("no images"), AIMessage(content="ok")]
    out = _node(llm)({"messages": [_msg()], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    second = llm.invoke.call_args_list[1].args[0][-1].content[1]
    assert second["type"] == "text" and "not sent" in second["text"]
    assert out["turn_notices"] == ["model rejected media; sent as text"]
    assert caps.input_modalities("m", "openai") == frozenset({"text", "audio", "video", "file"})


def test_agent_node_400_without_media_raises(monkeypatch):
    from unittest.mock import MagicMock
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = _BadRequest("bad")
    with pytest.raises(_BadRequest):
        _node(llm)({"messages": [HumanMessage(content="hi")], "turn_notices": []},
                   {"configurable": {"thread_id": "t"}})
```

If `make_agent_node` requires more positional state keys or a `runner`, copy the minimal construction from the nearest existing agent-node test (`git grep -n "make_agent_node(" tests`) and keep the assertions above.

- [ ] **Step 6: Summarizer transcript**

In `compaction/summarizer.py` `_render_transcript`, after `text = extract_text(m.content)`:

```python
        if media := media_description(m.content):
            text = f"{text}\n{media}" if text else media
```

with `from ziro.io.media_filter import media_description`. Add to `tests/test_media_filter.py`:

```python
def test_summarizer_transcript_mentions_media():
    from ziro.compaction.summarizer import _render_transcript
    assert "[image a.png: png, 5 B]" in _render_transcript([_msg()])
```

- [ ] **Step 7: Audit other LLM calls on state messages**

Run: `git grep -n "\.invoke(\|\.ainvoke(" -- packages/ziro-core/src/ziro/graph packages/ziro-core/src/ziro/compaction packages/ziro-core/src/ziro/memory packages/ziro-core/src/ziro/guardrails`
For every call whose input includes `state["messages"]` objects (not rendered text), route the list through `prepare_for_model` first. The agent node and summarizer are done; record the rest in the commit body.

- [ ] **Step 8: Run tests**

Run: `uv run pytest tests/test_media_filter.py tests/test_compaction*.py tests/test_nodes*.py -v`
Expected: PASS

- [ ] **Step 9: Commit**

```bash
git add packages/ziro-core/src/ziro tests/test_media_filter.py
git commit -m "feat(graph): send-time media filter with provider-rejection retry"
```

---

### Task 9: Media-aware `read_file`, binary stub, `glob_files` ignore_dirs, follow-up message

**Files:**
- Modify: `packages/ziro-core/src/ziro/fs/tools.py:189-378`
- Modify: `packages/ziro-core/src/ziro/tools/bootstrap.py:89-94` (pass attachment config)
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py:965-983` (follow-up message)
- Test: `tests/test_read_file_media.py`

**Interfaces:**
- Consumes: `classify`, `MEDIA_KINDS`, `describe`, `skill_hint` (Task 1); `media_block`, `AttachmentConfig` (Task 4); `MEDIA_FOLLOWUP` (Task 5).
- Produces: `make_fs_tools(cfg: FsConfig, attach_cfg: AttachmentConfig | None = None) -> list[BaseTool]`; `read_file` is `response_format="content_and_artifact"` with artifact `dict[str, object] | None`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_read_file_media.py
from __future__ import annotations

import base64
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.fs.models import FsConfig
from ziro.fs.tools import make_fs_tools
from ziro.io import media_store

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
_CFG = {"configurable": {"thread_id": "t1"}}


@pytest.fixture
def tools(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.png").write_bytes(_PNG)
    (root / "b.png").write_bytes(_PNG + b"x")
    (root / "r.docx").write_bytes(b"PK\x03\x04\x00")
    (root / "t.txt").write_text("hello\n")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "x.js").write_text("1")
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(media_store, "DATA_DIR", tmp_path / "data")
    return {t.name: t for t in make_fs_tools(FsConfig())}


def _call(tool, args, cid="c1"):
    return tool.invoke({"type": "tool_call", "name": tool.name, "args": args, "id": cid}, _CFG)


def test_text_unchanged(tools):
    msg = _call(tools["read_file"], {"path": "t.txt"})
    assert msg.content == "1\thello" and msg.artifact is None
    assert tools["read_file"].invoke({"path": "t.txt"}, _CFG) == "1\thello"


def test_image_returns_stub_and_artifact(tools):
    msg = _call(tools["read_file"], {"path": "a.png"})
    assert msg.content == "[image a.png: png 1x1, 67 B, attached below]"
    assert msg.artifact["type"] == "image" and msg.artifact["ziro_name"] == "a.png"


def test_binary_stub_names_skill(tools):
    out = tools["read_file"].invoke({"path": "r.docx"}, _CFG)
    assert out == "[binary file: r.docx, 5 B. Use the docx skill to read it.]"


def test_glob_skips_ignore_dirs(tools):
    out = tools["glob_files"].invoke({"pattern": "**/*"}, _CFG)
    assert "node_modules" not in out


async def test_followup_after_all_tool_messages(tools):
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.graph.state import MEDIA_FOLLOWUP
    from ziro.tools.registry import ToolRegistry

    node = make_dynamic_tool_node([tools["read_file"]], [], ToolRegistry())
    ai = AIMessage(content="", tool_calls=[
        {"name": "read_file", "args": {"path": "a.png"}, "id": "1"},
        {"name": "read_file", "args": {"path": "b.png"}, "id": "2"},
    ])
    out = await node({"messages": [HumanMessage(content="go"), ai], "active_tools": []}, _CFG)
    msgs = out["messages"]
    assert [type(m) for m in msgs] == [ToolMessage, ToolMessage, HumanMessage]
    follow = msgs[2]
    assert follow.additional_kwargs[MEDIA_FOLLOWUP] is True
    assert [b["ziro_name"] for b in follow.content[1:]] == ["a.png", "b.png"]
```

`_PNG` is 67 bytes; if the stub size differs, print `len(_PNG)` and fix the expected string.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_read_file_media.py -v`
Expected: FAIL (`msg.artifact` missing / stub text mismatch)

- [ ] **Step 3: Implement `read_file` changes**

Change the signature to `def make_fs_tools(cfg: FsConfig, attach_cfg: "AttachmentConfig | None" = None) -> list:` (import `AttachmentConfig` under `TYPE_CHECKING`; at runtime `from ziro.io.attachments import AttachmentConfig, media_block` inside the function). Set `acfg = attach_cfg or AttachmentConfig()`.

Rename the existing `read_file` body into an inner function `_read_text(path, offset, limit, config) -> str` (no decorator, same code). Then:

```python
    @tool(response_format="content_and_artifact")
    def read_file(
        path: str,
        offset: int | None = None,
        limit: int | None = None,
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
    ) -> tuple[str, dict[str, object] | None]:
        """Read a file from the project. Text files return numbered lines
        (``lineno\\tline``); ``offset`` is the 1-based first line (default 1),
        ``limit`` caps the lines returned. Images, audio, video and PDFs are
        attached for you to see when your model accepts them. Paths are relative
        to the project root."""
        tid, ws = _turn_ctx(config)
        target, reason = _resolve(path, cfg, tid, ws)
        if target is None or not target.is_file():
            return _read_text(path, offset, limit, config), None
        gi = _gitignore()
        if gi is not None and gi.ignored(target):
            return _read_text(path, offset, limit, config), None
        kind = classify(target)
        if kind in MEDIA_KINDS:
            if not tid:
                return f"[{kind} file: {path}; media needs a thread context]", None
            name = target.relative_to(WORKSPACE_ROOT.resolve()).as_posix() \
                if target.is_relative_to(WORKSPACE_ROOT.resolve()) else path
            block, note = media_block(target, name, kind, tid, acfg)
            if block is None:
                return f"[{note}]", None
            return f"[{describe(block)}, attached below]", block
        if kind == "binary":
            size = target.stat().st_size
            hint = skill_hint(target.name)
            tail = f" Use the {hint} skill to read it." if hint else ""
            return f"[binary file: {path}, {format_size(size)}.{tail}]", None
        return _read_text(path, offset, limit, config), None
```

Import `classify, MEDIA_KINDS, describe, format_size, skill_hint` from `ziro.io.media`. `_read_text` keeps the old `_looks_binary` fallback for unknown binary content.

`glob_files`: inside the match loop, after computing `rel`, add:

```python
            if any(part in cfg.ignore_dirs for part in Path(rel).parts[:-1]):
                continue  # same pruning grep does: no .venv / node_modules noise
```

`tools/bootstrap.py`: pass the agent's caps: `make_fs_tools(fcfg, profile.load_attachment_config() if profile is not None else None)`.

- [ ] **Step 4: Follow-up message in the tool node**

In `dynamic_tool_node`, before the loop add `media_artifacts: list[dict[str, object]] = []`. In the non-Command branch, after appending the `ToolMessage`:

```python
                art = getattr(result, "artifact", None)
                if is_media_block(art):
                    media_artifacts.append(art)
```

After the loop, before `if state_update:`:

```python
        if media_artifacts:
            # One user-role message AFTER every ToolMessage of the round: OpenAI
            # needs tool results contiguous after the tool-calling message, and
            # tool-result media is not portable across providers.
            out_messages.append(HumanMessage(
                content=[{"type": "text", "text": "Media returned by read_file:"}, *media_artifacts],
                additional_kwargs={MEDIA_FOLLOWUP: True},
            ))
```

Imports: `HumanMessage` (already imported in `nodes.py` or add), `MEDIA_FOLLOWUP` from `ziro.graph.state`, `is_media_block` from `ziro.io.media`.

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/test_read_file_media.py tests/test_fs_tools*.py tests/test_fs*.py -v`
Expected: PASS. Existing tests that asserted `[binary file not shown: ...]` change to the new stub; update their expected strings.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro tests
git commit -m "feat(fs): read_file attaches media; binary skill hint; glob skips ignore_dirs"
```

---

### Task 10: Token estimates for media

**Files:**
- Modify: `packages/ziro-core/src/ziro/compaction/tokenizer.py:33-105`
- Test: `tests/test_tokenizer_media.py`

**Interfaces:**
- Produces: `_media_tokens(m: BaseMessage) -> int` (module-private), added to both `count_tokens` message paths.

- [ ] **Step 1: Write failing test**

```python
# tests/test_tokenizer_media.py
from langchain_core.messages import HumanMessage

from ziro.compaction.tokenizer import count_tokens


def _with(block):
    return [HumanMessage(content=[{"type": "text", "text": ""}, block])]


def test_image_dims_formula_and_cap():
    small = {"type": "image", "ziro_media": "k", "ziro_dims": [750, 100]}
    huge = {"type": "image", "ziro_media": "k", "ziro_dims": [4000, 4000]}
    nodims = {"type": "image", "ziro_media": "k"}
    assert count_tokens(_with(small), "x/y") >= 100
    assert 1600 <= count_tokens(_with(huge), "x/y") < 1700
    assert 1000 <= count_tokens(_with(nodims), "x/y") < 1100


def test_other_kinds():
    assert 1500 <= count_tokens(_with({"type": "audio", "ziro_media": "k"}), "x/y") < 1600
    assert 5000 <= count_tokens(_with({"type": "video", "ziro_media": "k"}), "x/y") < 5100
    assert 2000 <= count_tokens(_with({"type": "file", "ziro_media": "k", "ziro_bytes": 100_000}), "x/y") < 2100
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_tokenizer_media.py -v`
Expected: FAIL (counts near 0)

- [ ] **Step 3: Implement**

```python
def _media_tokens(m: BaseMessage) -> int:
    """Rough per-block cost so the context badge and compaction trigger see media.
    ponytail: flat audio/video guesses; switch to duration-based if a provider
    reports real usage we can calibrate against."""
    content = getattr(m, "content", None)
    if not isinstance(content, list):
        return 0
    n = 0
    for b in content:
        if not is_media_block(b):
            continue
        kind = b.get("type")
        if kind == "image":
            dims = b.get("ziro_dims")
            n += min(1600, math.ceil(dims[0] * dims[1] / 750)) if dims else 1000
        elif kind == "audio":
            n += 1500
        elif kind == "video":
            n += 5000
        else:  # file (pdf)
            n += math.ceil(int(b.get("ziro_bytes", 0)) / 50)
    return n
```

In `count_tokens`, change the OpenAI branch to `return int(...get_num_tokens_from_messages(msg_list)) + sum(_media_tokens(m) for m in msg_list)` and the final line to `return sum(_heuristic_count(_message_text(m)) + _media_tokens(m) for m in msg_list)`. Imports: `import math`, `from ziro.io.media import is_media_block`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_tokenizer_media.py tests/test_tokenizer*.py tests/test_context_badge.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/compaction/tokenizer.py tests/test_tokenizer_media.py
git commit -m "feat(compaction): count media blocks in token estimates"
```

---

### Task 11: Delete media with the thread

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/checkpointer.py:37-52`
- Test: `tests/test_media_store.py` (append)

- [ ] **Step 1: Write failing test**

```python
async def test_delete_thread_removes_media(monkeypatch):
    from ziro.memory import checkpointer
    key = media_store.put(b"x", ".png", "gone")
    monkeypatch.setattr("ziro.state.threads_index.delete_entry", lambda tid: True)

    class _Saver:
        async def adelete_thread(self, tid): return None

    assert await checkpointer.delete_thread("gone", checkpointer=_Saver()) is True
    assert media_store.get(key) is None
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_media_store.py::test_delete_thread_removes_media -v`
Expected: FAIL (`media_store.get(key)` still returns bytes)

- [ ] **Step 3: Implement**

In `delete_thread`, after the purge try/except:

```python
    from ziro.io.media_store import clear_thread

    clear_thread(thread_id)  # @ref / read_file media for this thread
```

- [ ] **Step 4: Run tests and commit**

Run: `uv run pytest tests/test_media_store.py tests/test_delete_thread*.py -v`
Expected: PASS

```bash
git add packages/ziro-core/src/ziro/memory/checkpointer.py tests/test_media_store.py
git commit -m "feat(memory): delete a thread's media with the thread"
```

---

### Task 12: Project path list and ranking

**Files:**
- Create: `app/tui/path_index.py`
- Test: `tests/test_path_index.py`

**Interfaces:**
- Consumes: `ziro.fs.tools.is_gitignored`, `is_denied` (Task 3).
- Produces: `list_project_paths(root: Path, fs_cfg: FsConfig) -> list[str]` (dirs end with `/`); `rank(paths: list[str], query: str, limit: int = 50) -> list[str]`; `class PathIndex(root: Path, fs_cfg: FsConfig)` with `paths: list[str]`, `stale() -> bool`, `rebuild() -> None` (blocking; call from a worker thread).

- [ ] **Step 1: Write failing tests**

```python
# tests/test_path_index.py
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.tui import path_index
from ziro.fs.models import FsConfig


def _tree(root: Path) -> None:
    (root / "src" / "ui").mkdir(parents=True)
    (root / "src" / "ui" / "shot.png").write_bytes(b"x")
    (root / "src" / "main.py").write_text("x")
    (root / "build").mkdir()
    (root / "build" / "out.js").write_text("x")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "m.js").write_text("x")
    (root / ".env").write_text("S=1")
    (root / ".gitignore").write_text("build/\n")
    (root / "README.md").write_text("x")


@pytest.fixture
def plain(tmp_path, monkeypatch) -> Path:
    _tree(tmp_path)
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", tmp_path)
    return tmp_path


@pytest.fixture
def repo(plain) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=plain, check=True)
    return plain


@pytest.mark.parametrize("fx", ["plain", "repo"])
def test_lists_files_and_dirs_respecting_ignores(fx, request):
    root = request.getfixturevalue(fx)
    paths = path_index.list_project_paths(root, FsConfig())
    assert "src/" in paths and "src/ui/" in paths
    assert "src/ui/shot.png" in paths and "README.md" in paths
    assert not any(p.startswith(("build", "node_modules")) for p in paths)
    assert ".env" not in paths


def test_git_failure_falls_back(plain, monkeypatch):
    monkeypatch.setattr(path_index, "_git_files", lambda root: None)
    assert "src/main.py" in path_index.list_project_paths(plain, FsConfig())


def test_rank_fuzzy_basename_then_length():
    paths = ["docs/screenshots/", "src/ui/shot.png", "tests/shot_test.py", "a/b/c/shot.png"]
    out = path_index.rank(paths, "shot")
    assert out[0] == "src/ui/shot.png"
    assert set(out) == set(paths)


def test_rank_empty_query_lists_top_level():
    assert path_index.rank(["src/", "src/a.py", "README.md"], "") == ["src/", "README.md"]


def test_cap(plain, monkeypatch):
    monkeypatch.setattr(path_index, "CAP", 3)
    assert len(path_index.list_project_paths(plain, FsConfig())) == 3
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_path_index.py -v`
Expected: FAIL with `ImportError: cannot import name 'path_index'`

- [ ] **Step 3: Implement**

```python
# app/tui/path_index.py
"""Project paths for the ``@`` picker.

``git ls-files --cached --others --exclude-standard`` gives the list with git's
own ignore semantics (nested .gitignore, negation, global excludes). Outside a
repo, or without git, an ``os.walk`` with the fs tools' gitignore oracle stands
in. Both drop ``deny_paths``. In memory only; rebuilt lazily when stale, on a
worker thread (output is captured, never printed)."""

from __future__ import annotations

import fnmatch
import os
import subprocess
import time
from pathlib import Path

from ziro.fs.models import FsConfig

CAP = 50_000
TTL_S = 5.0


def _git_files(root: Path) -> list[str] | None:
    try:
        res = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root, capture_output=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    return [p for p in res.stdout.decode("utf-8", "replace").split("\0") if p]


def _walk_files(root: Path, fs_cfg: FsConfig) -> list[str]:
    from ziro.fs.tools import is_gitignored

    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames
                       if d not in fs_cfg.ignore_dirs and not is_gitignored(here / d, fs_cfg)]
        for fn in filenames:
            p = here / fn
            if not is_gitignored(p, fs_cfg):
                out.append(p.relative_to(root).as_posix())
        if len(out) >= CAP:
            break
    return out


def list_project_paths(root: Path, fs_cfg: FsConfig) -> list[str]:
    from ziro.core.resources import effective_fs_deny_paths

    files = _git_files(root)
    if files is None:
        files = _walk_files(root, fs_cfg)
    deny = effective_fs_deny_paths(fs_cfg)
    ignore = set(fs_cfg.ignore_dirs)

    def keep(rel: str) -> bool:
        parts = rel.split("/")
        if any(p in ignore for p in parts[:-1]):
            return False
        return not any(fnmatch.fnmatchcase(p, pat) for p in parts for pat in deny)

    files = sorted(f for f in files if keep(f))
    dirs = sorted({"/".join(f.split("/")[:i]) + "/"
                   for f in files for i in range(1, f.count("/") + 1)})
    return (dirs + files)[:CAP]


def rank(paths: list[str], query: str, limit: int = 50) -> list[str]:
    """Fuzzy score, then basename hit, then shorter path.
    ponytail: linear scan per keystroke; fine to ~50k paths, prefilter if it lags."""
    if not query:
        return [p for p in paths if p.rstrip("/").count("/") == 0][:limit]
    from textual.fuzzy import Matcher

    matcher = Matcher(query)
    q = query.lower()
    scored: list[tuple[float, int, int, str]] = []
    for p in paths:
        score = matcher.match(p)
        if score > 0:
            base = p.rstrip("/").rsplit("/", 1)[-1].lower()
            scored.append((-score, 0 if q in base else 1, len(p), p))
    scored.sort()
    return [s[-1] for s in scored[:limit]]


class PathIndex:
    def __init__(self, root: Path, fs_cfg: FsConfig) -> None:
        self.root = root
        self.fs_cfg = fs_cfg
        self.paths: list[str] = []
        self._built_at = 0.0

    def stale(self) -> bool:
        return time.monotonic() - self._built_at > TTL_S

    def rebuild(self) -> None:
        self.paths = list_project_paths(self.root, self.fs_cfg)
        self._built_at = time.monotonic()
```

`rank`'s first assertion relies on `Matcher` scoring `src/ui/shot.png` at least as high as the others; if Textual's score order differs, the basename and length tiebreaks still put it before `a/b/c/shot.png`. If the test fails on ordering, print the scores and make the assertion `out.index("src/ui/shot.png") < out.index("a/b/c/shot.png")` instead (that is the behavior we need).

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_path_index.py -v`
Expected: PASS (7 tests)

- [ ] **Step 5: Commit**

```bash
git add app/tui/path_index.py tests/test_path_index.py
git commit -m "feat(tui): project path list via git ls-files with fuzzy ranking"
```

---

### Task 13: `@` mode in the TUI suggestion popup

**Files:**
- Modify: `app/tui/widgets.py:530-700` (`CommandSuggestions`)
- Modify: `app/tui/app.py:~467` (construct), `~1194-1275` (`action_complete_command`, `on_text_area_changed`, `on_chat_input_submitted`)
- Test: `tests/test_tui_at_picker.py`

**Interfaces:**
- Consumes: `PathIndex`, `rank` (Task 12).
- Produces: `CommandSuggestions(commands, arg_providers=None, paths_provider: Callable[[], list[str]] | None = None)`; attributes `mode: Literal["", "cmd", "plugin", "at"]`, `at_token_len: int`; module function `at_token(before_cursor: str) -> str | None`; app helper `_apply_suggestion(insert: str) -> None`.

- [ ] **Step 1: Write failing unit tests (pure logic)**

```python
# tests/test_tui_at_picker.py
from __future__ import annotations

import pytest

from app.tui.widgets import CommandSuggestions, at_token, at_insert


@pytest.mark.parametrize("before,expected", [
    ("look at @sr", "sr"),
    ("@", ""),
    ('see @"my d', '"my d'),
    ("email me@x", None),
    ("/model gpt", None),
    ("done @src/a.py ", None),
])
def test_at_token(before, expected):
    assert at_token(before) == expected


def test_at_insert_quotes_and_dirs():
    assert at_insert("src/a.py") == "@src/a.py "
    assert at_insert("my dir/b.md") == '@"my dir/b.md" '
    assert at_insert("src/") == "@src/"
    assert at_insert("my dir/") == '@"my dir/'


def test_compute_at_mode_ranks_paths():
    sug = CommandSuggestions([], paths_provider=lambda: ["src/", "src/ui/shot.png", "README.md"])
    items = sug._compute("look @shot")
    assert items[0][1] == "@src/ui/shot.png "
    assert sug.mode == "at" and sug.at_token_len == len("@shot")
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_tui_at_picker.py -v`
Expected: FAIL with `ImportError: cannot import name 'at_token'`

- [ ] **Step 3: Implement in `widgets.py`**

Module-level helpers (above `CommandSuggestions`):

```python
_AT_TOKEN = re.compile(r'(?<!\S)@("[^"]*|[^\s"]*)$')


def at_token(before_cursor: str) -> str | None:
    """The partial ``@`` reference ending at the cursor, without the ``@``."""
    if before_cursor[:1] in ("/", "#"):
        return None
    m = _AT_TOKEN.search(before_cursor)
    return m.group(1) if m else None


def at_insert(path: str) -> str:
    """Text replacing the ``@token``. A folder stays open (no closing quote or
    space) so the picker keeps drilling down."""
    is_dir = path.endswith("/")
    if " " in path:
        return f'@"{path}' if is_dir else f'@"{path}" '
    return f"@{path}" if is_dir else f"@{path} "
```

`CommandSuggestions.__init__`: add `paths_provider: "Callable[[], list[str]] | None" = None` (before `*args`), store it, and init `self.mode = ""` and `self.at_token_len = 0`. In `_compute`, at the top:

```python
        token = at_token(value)
        if token is not None and self._paths_provider is not None:
            self._grouped = False
            self.mode = "at"
            self.at_token_len = len(token) + 1
            from app.tui.path_index import rank

            query = token.lstrip('"')
            return [(p, at_insert(p)) for p in rank(self._paths_provider(), query)]
```

and set `self.mode = "plugin"` / `"cmd"` / `""` in the existing branches and in `_hide`. Update the class docstring: "`@` mode: when the text before the cursor ends in an `@token`, rank project paths (see `app/tui/path_index.py`)."

Import `re` and `Callable` at the top of `widgets.py` if absent.

- [ ] **Step 4: Wire the app**

Construction (`app.py` ~467): pass `paths_provider=self._project_paths`. Add to the app:

```python
    def _project_paths(self) -> list[str]:
        """Paths for the @ picker. Returns the current (possibly stale) list and
        kicks a background rebuild when it is old; the popup refreshes itself
        when the rebuild lands."""
        idx = self._path_index
        if idx is None:
            from app.tui.path_index import PathIndex
            from ziro.core.config import load_fs_config
            from ziro.core.paths import WORKSPACE_ROOT

            fs_cfg = self.runner.fs_cfg if self.runner is not None else load_fs_config()
            idx = self._path_index = PathIndex(WORKSPACE_ROOT.resolve(), fs_cfg)
        if idx.stale() and not self._path_rebuild_running:
            self._path_rebuild_running = True
            self.run_worker(self._rebuild_paths, thread=True, exclusive=False, group="paths")
        return idx.paths

    def _rebuild_paths(self) -> None:
        # Worker thread: no stdout/stderr here (subprocess output is captured).
        assert self._path_index is not None
        self._path_index.rebuild()
        self.call_from_thread(self._paths_ready)

    def _paths_ready(self) -> None:
        self._path_rebuild_running = False
        self.query_one(CommandSuggestions).update_for(self._text_before_cursor())
```

Initialize `self._path_index: "PathIndex | None" = None` and `self._path_rebuild_running = False` in `__init__`. Add:

```python
    def _text_before_cursor(self) -> str:
        ta = self.query_one(ChatInput)
        return ta.get_text_range((0, 0), ta.cursor_location)
```

Replace `on_text_area_changed`'s body with `self.query_one(CommandSuggestions).update_for(self._text_before_cursor())`, and add a cursor-move handler so the popup follows the caret:

```python
    def on_text_area_selection_changed(self, event: ChatInput.SelectionChanged) -> None:
        sug = self.query_one(CommandSuggestions)
        if sug.mode == "at" or at_token(self._text_before_cursor()) is not None:
            sug.update_for(self._text_before_cursor())
```

Token replacement helper used by Tab and Enter:

```python
    def _apply_suggestion(self, insert: str) -> None:
        """Replace only the @token before the cursor (keeps text before and after)."""
        prompt = self.query_one(ChatInput)
        sug = self.query_one(CommandSuggestions)
        before = self._text_before_cursor()
        after = prompt.text[len(before):]
        new_before = before[: len(before) - sug.at_token_len] + insert
        prompt.value = new_before + after
        prompt.cursor_location = prompt.document.get_location_from_index(len(new_before))
        sug.update_for(new_before)
```

Verify the Textual API names exist before relying on them:
Run: `uv run python -c "from textual.widgets import TextArea; from textual.document._document import Document; print(hasattr(TextArea,'get_text_range'), hasattr(Document,'get_location_from_index'))"`
Expected: `True True`. If `get_location_from_index` is missing, compute the location: `row = new_before.count('\n'); col = len(new_before) - (new_before.rfind('\n') + 1); prompt.cursor_location = (row, col)`. Note `prompt.text[len(before):]` assumes `get_text_range` returns the exact prefix of `prompt.text`; both use `\n` line breaks in a TextArea document.

In `action_complete_command`: if `suggestions.mode == "at"`: `self._apply_suggestion(insert); return` before the existing body. In `on_chat_input_submitted`, inside `if sug.display and sug.selected_insert is not None:` add first:

```python
            if sug.mode == "at":
                self._apply_suggestion(sug.selected_insert)
                return  # Enter picks a path; it never submits
```

Esc already hides the popup through the existing binding; confirm with `git grep -n "escape" app/tui/app.py` and, if Esc does not call `_hide_suggestions`, add it to the existing escape action.

- [ ] **Step 5: Pilot test for token replacement**

Append to `tests/test_tui_at_picker.py`, reusing the fake runner and app factory from `tests/test_tui.py` (import `_make_app` or the equivalent helper that file defines; read its top 200 lines first):

```python
async def test_at_completion_replaces_only_token(monkeypatch):
    from tests.test_tui import _make_app  # existing helper
    app = _make_app()
    async with app.run_test() as pilot:
        app._path_index = type("I", (), {"paths": ["src/ui/shot.png"], "stale": lambda s: False})()
        prompt = app.query_one("ChatInput")
        prompt.value = "compare  with x"
        prompt.cursor_location = (0, len("compare "))
        await pilot.press("@", "s", "h", "o")
        await pilot.press("tab")
        assert prompt.text == "compare @src/ui/shot.png  with x"
        assert app.query_one("CommandSuggestions").display is False
```

If `tests/test_tui.py` has no reusable factory, build the app the way its first pilot test does and keep these assertions.

- [ ] **Step 6: Run tests**

Run: `uv run pytest tests/test_tui_at_picker.py tests/test_tui.py tests/test_tui_suggestions*.py -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add app/tui tests/test_tui_at_picker.py
git commit -m "feat(tui): @ path picker with token-only completion"
```

---

### Task 14: TUI replay of references

**Files:**
- Modify: `app/tui/app.py:824-875` (`_replay_history`)
- Test: `tests/test_tui.py` (append)

- [ ] **Step 1: Write failing test**

Append to `tests/test_tui.py` (it defines `_HistoryRunner` and imports `ZiroTUI`; same pattern as `test_replay_renders_plugin_chip_not_template`):

```python
async def test_replay_shows_attached_line_and_skips_synthetic():
    from langchain_core.messages import AIMessage, HumanMessage

    from app.tui.widgets import TranscriptLog

    real = HumanMessage(
        content=[{"type": "text", "text": "look @a.png @b.py"},
                 {"type": "image", "ziro_media": "k", "ziro_name": "a.png"}],
        additional_kwargs={"ziro_refs": [{"rel": "b.py", "kind": "text"}]})
    followup = HumanMessage(content="MEDIA FOLLOWUP BODY",
                            additional_kwargs={"ziro_media_followup": True})
    runner = _HistoryRunner(history=[real, followup, AIMessage(content="done")])
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._replay_history()
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "look @a.png @b.py" in text
        assert "attached: b.py, a.png" in text
        assert "done" in text
        assert "MEDIA FOLLOWUP BODY" not in text
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_tui.py::test_replay_shows_attached_line_and_skips_synthetic -v`
Expected: FAIL ("media" rendered as a user line; no attached line)

- [ ] **Step 3: Implement**

In `_replay_history`'s `HumanMessage` branch, first line: `if is_synthetic_human(m): continue` (import from `ziro.graph.state`). After `log.add_user(extract_text(m.content))`:

```python
                    names = [r["rel"] for r in m.additional_kwargs.get("ziro_refs") or []]
                    if isinstance(m.content, list):
                        names += [str(b["ziro_name"]) for b in m.content if is_media_block(b)]
                    if names:
                        log.write(f"[dim]attached: {markup_escape(', '.join(names))}[/dim]")
```

Also skip the synthetic `AIMessage` from `expand_refs`: it has no text, so the existing `if text:` already skips it.

- [ ] **Step 4: Run tests and commit**

Run: `uv run pytest tests/test_tui.py -k replay -v`
Expected: PASS

```bash
git add app/tui/app.py tests
git commit -m "feat(tui): replay shows attached refs, hides synthetic messages"
```

---

### Task 15: End-to-end turn through the runner

**Files:**
- Test: `tests/test_at_refs_integration.py`

- [ ] **Step 1: Write the test**

```python
# tests/test_at_refs_integration.py
"""A real TurnRunner turn with a fake LLM: @refs reach the first model call."""
from __future__ import annotations

import base64
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _sandbox(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("hello world\n")
    (ws / "shot.png").write_bytes(_PNG)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(ws))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    import ziro.fs.tools as fst
    from ziro.io import media_store, references
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", ws)
    monkeypatch.setattr(references, "WORKSPACE_ROOT", ws)
    monkeypatch.setattr(media_store, "DATA_DIR", tmp_path / "data")
    from ziro.core.embeddings import EmbeddingsProvider
    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="done")
    return llm


async def _turn(text, model):
    from ziro.graph.interrupts import render_non_interactive
    from ziro.runtime.runner import TurnRunner
    llm = _llm()
    runner = TurnRunner("alice", agent=None, thread_id=None, interactive=False,
                        profile=SpecProfile(AgentSpec(name="t", system_prompt="s", model=model)),
                        llm=llm, store=InMemoryStore(), checkpointer=MemorySaver())
    async with runner.session():
        human, _ = runner.make_human(text, None)
        res = await runner.run_turn(human, renderer=render_non_interactive)
    return llm.invoke.call_args_list[0].args[0], res


async def test_text_ref_is_pre_read_before_first_model_call():
    sent, res = await _turn("summarize @README.md", "claude-sonnet-5-5")
    assert any("hello world" in str(m.content) for m in sent)
    assert "attached: README.md" in res.notices


async def test_image_on_text_only_model_is_stubbed():
    sent, res = await _turn("what is @shot.png", "gpt-3.5-turbo")
    blocks = [b for m in sent if isinstance(m.content, list) for b in m.content]
    assert any(b.get("type") == "text" and "not sent: model has no image input" in b.get("text", "")
               for b in blocks)
    assert not any("base64" in b for b in blocks)
```

`AgentSpec` field name for the model: check `packages/ziro-core/src/ziro/spec.py` and use the real field (it may be `model`). If provider resolution for `gpt-3.5-turbo` needs `provider="openai"` on the spec, set it (provider and model resolve as one pair).

- [ ] **Step 2: Run**

Run: `uv run pytest tests/test_at_refs_integration.py -v`
Expected: PASS. A failure here means a wiring gap in Tasks 4-8; fix it in the owning file, not in the test.

- [ ] **Step 3: Commit**

```bash
git add tests/test_at_refs_integration.py
git commit -m "test: @refs end to end through TurnRunner"
```

---

### Task 16: Docs, schemas, agent guidance

**Files:**
- Modify: `apps/docs/interfaces/commands.mdx` (remove `/img`), `apps/docs/interfaces/tui.mdx` (picker), `apps/docs/interfaces/headless.mdx` (`--attach`, notices on stderr / `notices` in JSON)
- Create: `apps/docs/interfaces/file-references.mdx`; add it to the docs nav (`git grep -ln "interfaces/headless" apps/docs` finds the nav file)
- Modify: `README.md`, `AGENTS.md`, `.claude/skills/configuring-ziro-agents/config-files-reference.md`, `.claude/skills/configuring-ziro-agents/authoring-agents.md`
- Regenerate: `apps/web/public/schemas/v1/*.json`

- [ ] **Step 1: New docs page** `apps/docs/interfaces/file-references.mdx` with sections:
  1. Syntax: `@path`, `@"path with spaces"`, start of input or after a space, multiple per message (limit `max_refs_per_turn`, default 20), non-paths stay text.
  2. Picker: typing `@` in the TUI; fuzzy search across the project; gitignored and denied paths never listed; Tab/Enter inserts; folders drill down; Esc closes.
  3. What the model gets: text files pre-read with `read_file`; folders listed with `glob_files`; images/audio/video/PDF as native content when the model accepts them, otherwise a stub naming the file (and the skill for PDF/Office files).
  4. Provider table (copy from spec section 4) and custom providers' `input_modalities` (example JSON entry: `"my-llava": {"style": "openai", "base_url": "http://localhost:8000/v1", "models": ["llava"], "input_modalities": ["text", "image"]}`).
  5. `--attach` for files outside the project (media only, deny rules still apply).
  6. Notices: where they appear (TUI dim lines, `-p` stderr, `--json` `notices`).
  7. `attachment_policy.yaml` fields (`enabled`, `max_refs_per_turn`, `max_bytes`) and that the old `max_image_bytes` still works.
  No em-dashes.

- [ ] **Step 2: Edit existing docs**: remove every `/img` mention (`git grep -n "/img" apps/docs README.md`), point to the new page; README usage snippet becomes `explain @src/app.py and @docs/shot.png`.

- [ ] **Step 3: AGENTS.md**: under Gotchas add one bullet:
  "Synthetic user-role messages (`reprompt_nudge`, `budget_nudge`, `ziro_media_followup`, `ziro_ref_inline`) are not the user. Any scan for the latest user message or a turn boundary must use `is_synthetic_human` (`ziro/graph/state.py`)."
  Under "Tools available to the LLM" / Filesystem tools, note `read_file` returns media as an artifact re-attached by the tool node, and the media store at `<data>/media/<thread>/`. Under "Key modules", add `ziro/io/references.py`, `ziro/io/media_filter.py`, `ziro/graph/refs_node.py`, `app/tui/path_index.py`.

- [ ] **Step 4: Skill reference**: in `config-files-reference.md`, replace the `attachment_policy.yaml` field list with the new fields; add `input_modalities` to the custom provider entry. In `authoring-agents.md`, fix the one `vision`/`/img` mention found by `git grep -n "img\|vision" .claude/skills/configuring-ziro-agents`.

- [ ] **Step 5: Schemas**

Run: `uv run python -m app.cli.schema --write`
Expected: `agent-settings.schema.json` and `layer-settings.schema.json` change (attachments section). Then `uv run python -m app.cli.schema` (check mode) exits 0.

Run: `uv run ziro config doctor --project .`
Expected: no new errors.

- [ ] **Step 6: Em-dash and leftover sweep**

Run: `git diff master --name-only | xargs grep -n "—" ; git grep -n "parse_attachments\|supports_multimodal\|/img " -- apps README.md AGENTS.md .claude/skills packages app`
Expected: no output.

- [ ] **Step 7: Commit**

```bash
git add apps README.md AGENTS.md .claude/skills
git commit -m "docs: @ file references, media input, picker; drop /img"
```

---

### Task 17: Snapshot, full verification

- [ ] **Step 1: Picker snapshot (Linux/WSL only)**

In WSL, clone to `/tmp` (CRLF baselines fail on `/mnt/d`):
```bash
git clone /mnt/d/Lab/PythonPractice/deepagent_test /tmp/ziro-snap && cd /tmp/ziro-snap && git checkout feat/at-file-references && uv sync
```
Add to the existing snapshot test file (`git grep -ln "snap_compare" tests`) a case that types `look @sr` into the input with a stubbed `_path_index` (`paths=["src/", "src/ui/shot.png", "scripts/run.sh"]`) and snapshots the popup. Then:
```bash
uv run pytest tests/test_*_snapshots.py --snapshot-update -k at_picker && uv run pytest tests/test_*_snapshots.py
```
Copy the new `.svg` baseline back into the Windows checkout, commit:
```bash
git add tests && git commit -m "test(tui): @ picker snapshot"
```

- [ ] **Step 2: Full suite**

Run: `uv run pytest -n 4 -q`
Expected: all pass except the known flaky `test_pageup_scrolls_transcript_even_while_busy` (fails ~2/10 on master; rerun it alone to confirm).

- [ ] **Step 3: Types**

Run: `uv run mypy .`
Expected: `Success: no issues found`

- [ ] **Step 4: Live smoke (manual, real provider)**

Run: `uv run python -m app.main --user dev -p "what is in @README.md, one sentence"` and with an image on a vision model: `-p "describe @<some>.png"`; then switch to a text-only model on the same thread (`--thread <id> --model <text-only>`) and send "and now?" to confirm the turn succeeds with the stub. Record the commands and outcomes in the PR description.

- [ ] **Step 5: Final commit if anything changed; push only when the user asks.**
