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
    disallowed_tools:       # taken away from the above, or from the parent's tools when neither is given
      - rag:search_rag
    skills:                 # scoped skill names (subdirs under skills/)
      - deep-research
    soul: |                 # optional → soul_prompt
      A neutral, source-grounded scout.
    ---
    You are Scout. Your job is to … (this body becomes the system_prompt)

Parsing lives in the D86 splitter (``ziro.skills.frontmatter``): stdlib and ``yaml`` only. Both parts
are optional: a file with no frontmatter is all body; a file with no body is all
metadata.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ziro.skills.frontmatter import split_frontmatter

AGENT_MD_SUFFIX = ".agent.md"

# Capability names a subagent may demand of its route (``requires:`` frontmatter).
REQUIREMENTS: tuple[str, ...] = ("vision", "reasoning", "long_context")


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

    Frontmatter is a leading ``---`` fenced YAML block. No closing fence gives
    ``({}, <whole text>)``; malformed YAML inside a closed fence gives
    ``({}, <body after the fence>)``. Never raises on content.
    """
    return parse_agent_md_text(path.read_text(encoding="utf-8"))


def parse_agent_md_text(text: str) -> tuple[dict[str, object], str]:
    """Split text into frontmatter and body: the D86 splitter (``ziro.skills.frontmatter``)."""
    return split_frontmatter(text)


def parse_requires(frontmatter: Mapping[str, object]) -> tuple[tuple[str, ...], list[str]]:
    """``requires:`` -> ``(known values in file order, deduped; unknown values)``.

    Unknown values are reported, never enforced (the doctor flags them). A
    non-list value is unknown as a whole.
    """
    value = frontmatter.get("requires")
    if value is None:
        return (), []
    if not isinstance(value, list):
        return (), [repr(value)]
    known: list[str] = []
    unknown: list[str] = []
    for item in value:
        if isinstance(item, str) and item in REQUIREMENTS:
            if item not in known:
                known.append(item)
        else:
            unknown.append(item if isinstance(item, str) else repr(item))
    return tuple(known), unknown
