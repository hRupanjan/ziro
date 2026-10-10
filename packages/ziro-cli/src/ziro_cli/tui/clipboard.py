# ziro_cli/tui/clipboard.py
"""What is on the OS clipboard, as files an ``@`` reference can point at.

Terminals only paste text, so a copied screenshot never arrives as a paste.
On Ctrl+V the input box asks this module instead: an image is saved as a PNG
in a private per-user folder (outside ``~/.ziro``, which is deny-listed), and
files copied in a file manager come back as their paths. The ``@`` parser
then applies the usual outside-media rules. Pillow's ``ImageGrab`` covers
Windows and macOS natively; Linux needs ``wl-paste`` or ``xclip``.

Screenshots can hold secrets, so the folder is never a shared one: Windows
``%TEMP%`` is per-user; on POSIX it is the user's cache dir, not ``/tmp``,
kept at mode 0700, and refused if it is a symlink or owned by someone else.
Files are written to a fresh ``O_EXCL``/``O_NOFOLLOW`` temp name (0600) and
renamed into place, so a planted file or symlink is never written through."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

_KEEP_S = 86_400  # pasted images older than a day are removed on the next paste


def paste_dir(*, posix: bool = os.name != "nt") -> Path:
    if not posix:
        return Path(tempfile.gettempdir()) / "ziro-paste"  # %TEMP% is per-user
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(cache) / "ziro-paste"


def _private(d: Path) -> str | None:
    """Create ``d`` owner-only, or say why it cannot be trusted."""
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = d.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return f"clipboard image not saved: {d} is not a plain folder"
    if sys.platform != "win32":  # the form mypy narrows on
        if st.st_uid != os.getuid():
            return f"clipboard image not saved: {d} belongs to another user"
        if st.st_mode & 0o077:
            os.chmod(d, 0o700)
    return None


def _write_new(out: Path, data: bytes) -> None:
    """Write ``data`` to ``out`` without following or reusing anything planted
    there: a fresh exclusive temp name, then an atomic rename over ``out``."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.{time.monotonic_ns()}")
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, out)  # replaces a planted symlink itself, never its target
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _grab() -> object:
    from PIL import ImageGrab

    return ImageGrab.grabclipboard()


def _prune(d: Path) -> None:
    cutoff = time.time() - _KEEP_S
    for f in d.glob("*.png"):
        try:
            # lstat: a planted link is aged and removed as itself, never followed.
            if f.lstat().st_mtime < cutoff:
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
        from ziro.fs.tools import is_network_path, links_to_network

        # A copied-file list can name any path; never stat a share (that alone
        # contacts the host), nor a link that leads to one.
        return [p for p in map(Path, data)
                if not is_network_path(str(p)) and not links_to_network(p) and p.exists()], None
    if not isinstance(data, Image.Image):
        return [], None
    buf = io.BytesIO()
    data.save(buf, format="PNG")
    png = buf.getvalue()
    d = paste_dir()
    try:
        if (refusal := _private(d)) is not None:
            return [], refusal
        _prune(d)
        out = d / f"clipboard-{hashlib.sha256(png).hexdigest()[:16]}.png"
        st = out.lstat() if os.path.lexists(out) else None
        if st is None or not stat.S_ISREG(st.st_mode) or st.st_size != len(png):
            _write_new(out, png)  # missing, planted (symlink / other), or partial
    except OSError as exc:
        return [], f"clipboard image not saved: {exc.strerror or exc}"
    return [out], None
