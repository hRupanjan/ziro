"""Single-file subagent definition: ``*.agent.md`` (YAML frontmatter + Markdown body).

The harness-standard persona format (one file = one agent), used by the **subagent**
flow. Subagent definitions live in ``ziro/agents/.subagents/<id>.agent.md`` and are
fully self-contained — no sibling YAML policy files. The frontmatter carries the
metadata, the allowed tools/namespaces, and the scoped skills; the Markdown body is
the system prompt::

    ---
    name: Scout
    description: Focused research scout
    enabled: true
    model: null
    tools:                  # allowed tools (qualified names) and/or namespaces
      - rag:search_skills
      - memory:save_memory
    namespaces:             # whole namespaces (expanded to all their tools)
      - rag
    skills:                 # scoped skill names (subdirs under skills/)
      - deep-research
    soul: |                 # optional → soul_prompt
      A neutral, source-grounded scout.
    ---
    You are Scout. Your job is to … (this body becomes the system_prompt)

Parsing is intentionally tiny and dependency-light (stdlib + ``yaml``). Both parts
are optional: a file with no frontmatter is all body; a file with no body is all
metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

AGENT_MD_SUFFIX = ".agent.md"


@dataclass(frozen=True)
class AgentDefinition:
    frontmatter: dict[str, object]
    body: str
    source_id: str


def find_agent_mds(directory: Path) -> list[Path]:
    """Return every ``*.agent.md`` in ``directory`` (sorted), or ``[]``."""
    if not directory.is_dir():
        return []
    return sorted(directory.glob(f"*{AGENT_MD_SUFFIX}"))


def subagent_id_from_path(path: Path) -> str:
    """``.../scout.agent.md`` → ``scout`` (strip the ``.agent.md`` suffix)."""
    return path.name[: -len(AGENT_MD_SUFFIX)]


def parse_agent_md(path: Path) -> tuple[dict[str, object], str]:
    """Split an ``*.agent.md`` file into ``(frontmatter dict, body str)``.

    Frontmatter is a leading ``---`` fenced YAML block. Missing/empty/malformed
    frontmatter degrades to ``({}, <whole file>)`` — never raises on content.
    """
    return parse_agent_md_text(path.read_text(encoding="utf-8"))


def parse_agent_md_text(text: str) -> tuple[dict[str, object], str]:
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
