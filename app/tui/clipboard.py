# app/tui/clipboard.py
"""What is on the OS clipboard, as files an ``@`` reference can point at.

Terminals only paste text, so a copied screenshot never arrives as a paste.
On Ctrl+V the input box asks this module instead: an image is saved as a PNG
in a temp folder (outside ``~/.ziro``, which is deny-listed), and files
copied in a file manager come back as their paths. The ``@`` parser then
applies the usual outside-media rules. Pillow's ``ImageGrab`` covers Windows
and macOS natively; Linux needs ``wl-paste`` or ``xclip``."""

from __future__ import annotations

import hashlib
import io
import tempfile
import time
from pathlib import Path

_KEEP_S = 86_400  # pasted images older than a day are removed on the next paste


def paste_dir() -> Path:
    return Path(tempfile.gettempdir()) / "ziro-paste"


def _grab() -> object:
    from PIL import ImageGrab

    return ImageGrab.grabclipboard()


def _prune(d: Path) -> None:
    cutoff = time.time() - _KEEP_S
    for f in d.glob("*.png"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def clipboard_paths() -> tuple[list[Path], str | None]:
    """``(paths, notice)``. Empty with no notice when the clipboard holds
    neither an image nor files (the caller falls back to a text paste)."""
    from PIL import Image

    try:
        data = _grab()
    except (NotImplementedError, OSError) as exc:  # Linux without wl-paste / xclip
        return [], f"clipboard image paste unavailable: {exc}"
    if isinstance(data, list):
        return [p for p in map(Path, data) if p.exists()], None
    if not isinstance(data, Image.Image):
        return [], None
    buf = io.BytesIO()
    data.save(buf, format="PNG")
    png = buf.getvalue()
    d = paste_dir()
    d.mkdir(parents=True, exist_ok=True)
    _prune(d)
    out = d / f"clipboard-{hashlib.sha256(png).hexdigest()[:16]}.png"
    if not out.exists():
        out.write_bytes(png)
    return [out], None
