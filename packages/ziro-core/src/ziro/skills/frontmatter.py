"""The one YAML-frontmatter splitter (D86) for skills, commands and agents.

Stdlib and ``yaml`` only: the skills loader and the plugin manifest both import it,
so it must not pull in ``ziro.sources``, ``ziro.plugins`` or langchain.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml


def split_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Split text into frontmatter and body, degrading malformed YAML to empty."""
    frontmatter: dict[str, object] = {}
    body = text

    stripped = text.lstrip()
    if stripped.startswith("---"):
        # Drop any leading blank lines the lstrip consumed, then split on fences.
        rest = stripped[3:]
        end = rest.find("\n---")
        if end != -1:
            fm_text = rest[:end]
            body = rest[end + 4:]  # skip the closing "\n---"
            # Trim a single trailing newline left after the closing fence line.
            if body.startswith("\n"):
                body = body[1:]
            try:
                loaded = yaml.safe_load(fm_text)
                if isinstance(loaded, dict) and all(isinstance(key, str) for key in loaded):
                    frontmatter = loaded
            except yaml.YAMLError:
                frontmatter = {}

    return frontmatter, body.strip()


def read_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    """``split_frontmatter`` of a file; an unreadable or non-UTF-8 file gives ``({}, "")``."""
    try:
        return split_frontmatter(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return {}, ""


def tool_list(value: object) -> tuple[str, ...] | None:
    """Parse an ``allowed-tools`` / ``tools`` value (string or YAML list); ``None`` stays ``None``.

    A string splits on commas and whitespace outside parentheses, so
    ``Bash(git add:*, git status)`` stays one entry.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return tuple(re.findall(r"[^\s,(]+(?:\([^)]*\))?", value))
    if isinstance(value, list):
        return tuple(s for item in value if isinstance(item, str) and (s := item.strip()))
    return ()
