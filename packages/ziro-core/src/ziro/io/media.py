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
    except Exception:  # noqa: BLE001: dims are a nicety, never fatal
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
