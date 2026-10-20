"""AGENTS.md ingestion (F31): read a workspace project-instructions file and
return size-capped text for injection into the agent's system prompt.

Physically `packages/ziro-core/src/ziro/agents_md.py`; import as
`from ziro.agents_md import load_agents_md`. Distinct from
`ziro.core.agent_md` (which parses `*.agent.md` subagent definitions).
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel


class AgentsMdConfig(BaseModel):
    enabled: bool = True
    max_tokens: int = 2000  # chars/4 proxy, mirroring _cap_tool_text
    fallback: list[str] = ["AGENTS.md", "CLAUDE.md"]


def _cap(text: str, max_tokens: int) -> str:
    if not max_tokens or max_tokens <= 0:
        return text
    max_chars = max_tokens * 4
    if len(text) <= max_chars:
        return text
    dropped = len(text) - max_chars
    return text[:max_chars] + f"\n\n[...truncated {dropped} chars: AGENTS.md exceeded max_tokens={max_tokens}...]"


def _find(cfg: AgentsMdConfig, root: Path | None) -> tuple[Path, str] | None:
    if not cfg.enabled:
        return None
    if root is None:
        from ziro.core.paths import resolve_workspace_root

        root = resolve_workspace_root()
    for name in cfg.fallback:
        path = root / name
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError):
                continue
            if text:
                return path, text
    return None


def find_agents_md(cfg: AgentsMdConfig, root: Path | None = None) -> Path | None:
    """The file `load_agents_md` reads: the first `cfg.fallback` file under `root` with non-empty text."""
    found = _find(cfg, root)
    return found[0] if found else None


def load_agents_md(cfg: AgentsMdConfig, root: Path | None = None) -> str:
    """Return the size-capped project-instructions text, or "" when disabled/absent."""
    found = _find(cfg, root)
    return _cap(found[1], cfg.max_tokens) if found else ""
