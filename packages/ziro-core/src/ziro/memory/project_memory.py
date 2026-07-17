"""File-based, per-project memory: one fact per Markdown file with YAML
frontmatter, at ``~/.ziro/projects/<key>/memory/<name>.md``.

Read across a most-specific-first layer chain (a git worktree inherits its main
repo, D4); writes always land in layer 0, so a branch never pollutes the main
repo's facts. The index injected into the prompt is DERIVED here (D5) — there is
no stored ``MEMORY.md``, so no shared mutable file, so no lock and no
lost-update race between concurrent clients. Tolerant: a corrupt file is skipped
with a one-time warning; nothing here raises into a turn.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from ziro.core.paths import memory_layers
from ziro.state.fileio import atomic_write_text

_VALID_TYPES = {"convention", "constraint", "goal", "reference"}
_FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)
_WARNED_MALFORMED_PATHS: set[str] = set()  # Track paths already warned about malformed content


@dataclass
class Fact:
    name: str
    description: str
    type: str
    body: str
    layer: int  # 0 = most specific (own workspace)


def _slug(name: str) -> str:
    """Filesystem-safe stem from a fact name (also the on-disk identity)."""
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-").lower()
    return s or "fact"


def _parse(path: Path, layer: int) -> Fact | None:
    try:
        text = path.read_text("utf-8", "replace")
    except OSError:
        return None
    m = _FRONTMATTER.match(text)
    if not m:
        path_str = str(path)
        if path_str not in _WARNED_MALFORMED_PATHS:
            logger.warning("project memory: skipping malformed file {}", path)
            _WARNED_MALFORMED_PATHS.add(path_str)
        return None
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
    name = meta.get("name") or path.stem
    typ = meta.get("type", "convention")
    if typ not in _VALID_TYPES:
        typ = "convention"
    return Fact(
        name=name,
        description=meta.get("description", ""),
        type=typ,
        body=m.group(2).strip(),
        layer=layer,
    )


def write_fact(
    name: str,
    description: str,
    body: str,
    type_: str = "convention",
    *,
    workspace: Path | None = None,
) -> Path:
    """Write ``<slug(name)>.md`` to layer 0 (the session's own workspace)."""
    if type_ not in _VALID_TYPES:
        type_ = "convention"
    layer0 = memory_layers(workspace)[0]
    path = layer0 / f"{_slug(name)}.md"

    # Check for slug collision: if file exists and has a different name, warn
    if path.is_file():
        existing_fact = _parse(path, 0)
        if existing_fact is not None and existing_fact.name != name:
            logger.warning(
                "project memory: slug collision at {} — existing name '{}' differs from incoming '{}'",
                path,
                existing_fact.name,
                name,
            )

    doc = (
        f"---\nname: {name}\ndescription: {description}\ntype: {type_}\n---\n{body}\n"
    )
    atomic_write_text(path, doc)
    return path


def read_facts(workspace: Path | None = None, *, inherit: bool = True) -> list[Fact]:
    """All facts, most-specific-first, child shadowing parent by ``name``."""
    layers = memory_layers(workspace)
    if not inherit:
        layers = layers[:1]
    by_name: dict[str, Fact] = {}
    for idx, layer in enumerate(layers):
        if not layer.is_dir():
            continue
        for f in sorted(layer.glob("*.md")):
            fact = _parse(f, idx)
            if fact is None:
                continue
            by_name.setdefault(fact.name, fact)  # first (most specific) wins
    return sorted(by_name.values(), key=lambda f: f.name)


def render_index(facts: list[Fact], max_tokens: int) -> str:
    """``- name — description`` lines, capped at ~``max_tokens`` (chars/4 proxy)."""
    budget = max_tokens * 4
    lines: list[str] = []
    used = 0
    for f in facts:
        line = f"- {f.name} — {f.description}" if f.description else f"- {f.name}"
        if used + len(line) + 1 > budget:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def load_fact_body(
    name: str, workspace: Path | None = None, *, inherit: bool = True
) -> str | None:
    for f in read_facts(workspace, inherit=inherit):
        if f.name == name:
            return f.body
    return None


def forget_fact(name: str, workspace: Path | None = None) -> bool:
    """Delete a fact from layer 0 only (never an inherited parent layer)."""
    path = memory_layers(workspace)[0] / f"{_slug(name)}.md"
    if path.is_file():
        try:
            path.unlink()
            return True
        except OSError:
            return False
    return False
