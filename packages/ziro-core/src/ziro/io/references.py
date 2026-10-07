"""``@path`` references in user input, and ``--attach`` paths.

A token counts only at the start of the input or after whitespace, and only
when it resolves to an existing path, so prose like ``me@x.com`` or ``@team``
is left alone. Resolution reuses ``read_file``'s confinement and deny rules,
and also refuses gitignored paths (media never passes through ``read_file``,
so the check has to live here too).

With ``outside_media``, a path typed as outside the project (absolute, ``~``
or ``..``) may name a media file, like ``--attach``: the user wrote that
location themselves. Text outside stays unreadable (``read_file`` is
confined), so it gets a notice. Only front ends where the local user types
the message turn it on; the SDK and queue jobs may carry text from elsewhere
and stay confined."""

from __future__ import annotations

import os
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


def _outside_path(expanded: str) -> Path | None:
    """The typed path, made absolute against the project root without
    following symlinks, when it points outside the project; else ``None``.
    A project path that only resolves outside through a symlink does not
    count (the user did not ask for an outside file), and neither does a path
    typed through an alias of the project root (macOS ``/tmp`` vs
    ``/private/tmp``)."""
    root = WORKSPACE_ROOT.resolve()
    p = Path(expanded)
    lexical = Path(os.path.abspath(p if p.is_absolute() else root / p))
    if lexical.is_relative_to(root) or lexical.is_relative_to(os.path.abspath(WORKSPACE_ROOT)):
        return None
    return None if lexical.resolve().is_relative_to(root) else lexical


def _outside_ref(raw: str, typed: Path, fs_cfg: FsConfig) -> tuple[Ref | None, str]:
    from ziro.fs.tools import is_denied

    target = typed.resolve()
    if not target.exists():
        return None, ""  # prose like @/team
    if is_denied(typed, fs_cfg) or is_denied(target, fs_cfg):
        return None, f"[refused: sensitive path: {raw}]"
    kind = classify(target)
    if kind not in MEDIA_KINDS:
        return None, (f"@{raw}: outside the project, only media files "
                      "(image, audio, video, PDF) can be referenced from there")
    return Ref(rel=raw, path=target, kind=kind), ""


def _to_ref(raw: str, fs_cfg: FsConfig, outside_media: bool = False) -> tuple[Ref | None, str]:
    from ziro.fs.scratch import is_scratch_uri
    from ziro.fs.tools import is_gitignored, is_network_path, links_to_network, resolve_project_path

    if is_scratch_uri(raw):
        return None, ""
    if is_network_path(raw):
        return None, f"[refused: network path: {raw}]"
    try:
        expanded = os.path.expanduser(raw)
        if links_to_network(WORKSPACE_ROOT / expanded):  # an absolute path replaces the root
            return None, f"[refused: network path: {raw}]"
        if outside_media and fs_cfg.confine and (outside := _outside_path(expanded)) is not None:
            return _outside_ref(raw, outside, fs_cfg)
        target, reason = resolve_project_path(expanded, fs_cfg)
        if target is None:
            # Only a path the user really wrote (it exists) earns a refusal;
            # anything else stays literal prose, no notice.
            p = Path(expanded)
            return None, reason if (p if p.is_absolute() else WORKSPACE_ROOT / p).exists() else ""
        if not target.exists():
            return None, ""
        if is_gitignored(target, fs_cfg):
            return None, f"[refused: gitignored path: {raw}]"
        root = WORKSPACE_ROOT.resolve()
        rel = (target.relative_to(root) if target.is_relative_to(root) else target).as_posix() or "."
    except (OSError, ValueError):  # NUL bytes, invalid Windows chars, odd tokens
        return None, ""
    return Ref(rel=rel, path=target, kind=classify(target)), ""


def parse_refs(
    text: str, max_refs: int, fs_cfg: FsConfig, *, outside_media: bool = False
) -> tuple[list[Ref], list[str]]:
    refs: list[Ref] = []
    notices: list[str] = []
    seen: set[Path] = set()
    extra = 0
    for m in _REF.finditer(text):
        raw = m.group(1) or m.group(2)
        ref, reason = _to_ref(raw, fs_cfg, outside_media)
        if ref is None and not reason and m.group(2):
            stripped = raw.rstrip(_TRAIL)
            if stripped and stripped != raw:
                ref, reason = _to_ref(stripped, fs_cfg, outside_media)
        if ref is None and not reason and raw.startswith('"'):
            # The picker leaves a quoted folder open (@"my dir/) to keep drilling;
            # submitting it there would otherwise drop the reference silently.
            typed = text[m.start():].splitlines()[0].rstrip()
            reason = f"{typed}: no closing quote, left as text"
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
    """``--attach``: may point outside the project (explicit CLI consent).
    Deny rules always apply; inside the project gitignore applies too; outside
    the project only media is accepted (``read_file`` is confined to the
    project, so a text file outside it cannot be read)."""
    from ziro.fs.tools import is_denied, is_gitignored, is_network_path, links_to_network

    refs: list[Ref] = []
    notices: list[str] = []
    root = WORKSPACE_ROOT.resolve()
    for raw in paths:
        if is_network_path(raw) or links_to_network(Path(raw).expanduser()):
            notices.append(f"[refused: network path: {raw}]")
            continue
        target = Path(raw).expanduser().resolve()
        if not target.is_file():
            notices.append(f"--attach {raw}: file not found")
            continue
        if is_denied(target, fs_cfg):
            notices.append(f"[refused: sensitive path: {raw}]")
            continue
        inside = target.is_relative_to(root)
        if inside and is_gitignored(target, fs_cfg):
            notices.append(f"[refused: gitignored path: {raw}]")
            continue
        kind = classify(target)
        if not inside and kind not in MEDIA_KINDS:
            notices.append(
                f"--attach {raw}: outside the project, --attach takes media files only; "
                "reference project files with @path"
            )
            continue
        rel = target.relative_to(root).as_posix() if inside else raw
        refs.append(Ref(rel=rel, path=target, kind=kind))
    return refs, notices
