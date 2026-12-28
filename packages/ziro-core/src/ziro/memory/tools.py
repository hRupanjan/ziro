"""Memory tools over a ``MemoryProvider`` (C3).

Four async tools (``search_memory`` / ``read_memory`` / ``save_memory`` /
``forget_memory``) plus the ``load_project_memory`` alias. Scopes are resolved
from the run config (never from the model), every save is validated by
``ziro.memory.validation`` before the provider sees it, and every provider call
runs through ``ziro.core.aio.call`` under ``PROVIDER_TIMEOUT_S`` so a hung or
misbehaving host provider cannot hang a turn. A provider exception, timeout or
wrong-typed result raises ``RuntimeError("memory provider failed")``, which the
tool node turns into an error ToolMessage.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, NoReturn, cast

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolArg, tool
from loguru import logger

from ziro.core.aio import call
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import (
    Accepted,
    Merged,
    MemoryDraft,
    MemoryHit,
    MemoryItem,
    MemoryProvider,
    Rejected,
    Scope,
    split_id,
)
from ziro.memory.scopes import resolve_scopes
from ziro.memory.validation import validate_draft
from ziro.memory.write_scopes import ALL_KINDS, write_kinds
from ziro.memory.ziro_provider import ZiroMemoryProvider

if TYPE_CHECKING:
    from ziro.sources import ProfileLike

PROVIDER_TIMEOUT_S: float = 5.0
# ziro's own provider loads the embedding model on first use, and a new install
# downloads it then (about 90 MB).
MODEL_LOAD_TIMEOUT_S: float = 120.0


class _DefaultProfile:
    """Profile stub for callers without one: agent ``default`` and ``cfg``."""

    def __init__(self, cfg: MemoryConfig) -> None:
        self.agent_id = "default"
        self._cfg = cfg

    def load_memory_config(self) -> MemoryConfig:
        return self._cfg


def find_scope(qid: str, scopes: list[Scope]) -> Scope | None:
    """The first resolved scope matching ``qid``'s prefix, else ``None``."""
    parsed = split_id(qid)
    if parsed is None:
        return None
    kind, _key = parsed
    return next((scope for scope in scopes if scope.kind == kind), None)


def _model_pending(fn: Callable[..., object]) -> bool:
    """True when ``fn`` is ziro's own provider and its embedding model is not loaded yet."""
    from ziro.core.embeddings import EmbState, get_provider

    method = fn.func if isinstance(fn, partial) else fn
    return isinstance(getattr(method, "__self__", None), ZiroMemoryProvider) and get_provider().state in (
        EmbState.COLD, EmbState.WARMING)


async def _invoke(fn: Callable[..., object], *args: object) -> object:
    """One provider call under the tool timeout (sync providers run off-loop)."""
    timeout = MODEL_LOAD_TIMEOUT_S if _model_pending(fn) else PROVIDER_TIMEOUT_S
    try:
        return await asyncio.wait_for(call(fn, *args), timeout)
    except Exception as exc:  # noqa: BLE001 - any provider failure is a tool error
        logger.warning("memory provider call failed: {!r}", exc)
        if isinstance(exc, TimeoutError) and _model_pending(fn):
            raise RuntimeError("memory is still downloading its search model (about 90 MB, once); "
                               "try again in a few minutes") from exc
        raise RuntimeError("memory provider failed") from exc


def _wrong_type(op: str) -> NoReturn:
    logger.warning("memory provider returned the wrong type for {}", op)
    raise RuntimeError("memory provider failed")


def _scope_error(scope: str, *, allow_all: bool) -> str | None:
    if scope == "all" and allow_all:
        return None
    if scope not in ALL_KINDS:
        return f"rejected: unknown scope '{scope}'; use agent, user or project"
    return None


def _inherited_memory_dir(scope: Scope) -> str:
    from ziro.core.paths import memory_layers

    if scope.workspace is None:
        return ""
    layers = memory_layers(Path(scope.workspace))
    return str(layers[1] if len(layers) > 1 else layers[0])


async def search_text(
    provider: MemoryProvider,
    scopes: list[Scope],
    query: str,
    scope: str = "all",
    k: int = 5,
) -> str:
    """``- <id> | <title> | <snippet>`` lines, or ``no matches``."""
    problem = _scope_error(scope, allow_all=True)
    if problem is not None:
        return problem
    selected = [s for s in scopes if scope == "all" or s.kind == scope]
    raw = await _invoke(provider.search, selected, query, k)
    if isinstance(raw, list) and all(isinstance(hit, MemoryHit) for hit in raw):
        hits = [hit for hit in raw if isinstance(hit, MemoryHit)]
    else:
        _wrong_type("search")
    if not hits:
        return "no matches"
    return "\n".join(f"- {hit.entry.id} | {hit.entry.title} | {hit.snippet}" for hit in hits)


async def read_text(provider: MemoryProvider, scopes: list[Scope], qid: str) -> str:
    """``<id> (<origin>)`` / title / body, or ``not found: <id>``."""
    scope = find_scope(qid, scopes)
    if scope is None:
        return f"not found: {qid}"
    raw = await _invoke(provider.get, scope, qid)
    if raw is None:
        return f"not found: {qid}"
    if not isinstance(raw, MemoryItem):
        _wrong_type("get")
    return f"{raw.id} ({raw.origin})\n# {raw.title}\n{raw.body}"


async def forget_text(provider: MemoryProvider, writable: list[Scope], qid: str) -> str:
    """``forgot <id>`` (with the legacy caveat) or a rejection / not-found line.

    ``writable`` is the write set (deleting is a write), never the read scopes.
    """
    parsed = split_id(qid)
    if parsed is None:
        return f"not found: {qid}"
    scope = find_scope(qid, writable)
    if scope is None:
        return f"rejected: scope '{parsed[0]}' is not writable here"
    layer: object = None
    if isinstance(provider, ZiroMemoryProvider):
        layer = await _invoke(provider.layer_of, scope, qid)
        if layer is not None and layer not in ("own", "inherited", "legacy"):
            _wrong_type("layer_of")
        if layer is None:
            return f"not found: {qid}"
        if layer == "inherited":
            if scope.kind == "project":
                return f"rejected: inherited, forget in {await call(_inherited_memory_dir, scope)}"
            return "rejected: inherited from the main repo"
    removed = await _invoke(provider.forget, scope, qid)
    if not isinstance(removed, bool):
        _wrong_type("forget")
    if not removed:
        return f"not found: {qid}"
    if layer == "legacy":
        return f"forgot {qid} (legacy record: removed for every workspace)"
    return f"forgot {qid}"


async def save_text(
    provider: MemoryProvider,
    writable: list[Scope],
    draft: MemoryDraft,
    scope: str,
    *,
    max_body_chars: int,
) -> str:
    """``saved:``/``merged into``/``rejected:`` line for one validated save."""
    problem = _scope_error(scope, allow_all=False)
    if problem is not None:
        return problem
    target = next((s for s in writable if s.kind == scope), None)
    if target is None:
        return f"rejected: scope '{scope}' is not writable here"
    rejection = validate_draft(draft, max_body_chars=max_body_chars)
    if rejection is not None:
        return f"rejected: {rejection}"
    raw = await _invoke(partial(provider.save, origin="agent"), target, draft)
    if isinstance(raw, Accepted):
        return f"saved: {raw.id}"
    if isinstance(raw, Merged):
        return f"merged into {raw.into_id}"
    if isinstance(raw, Rejected):
        return f"rejected: {raw.reason}"
    _wrong_type("save")


def make_memory_tools(
    provider: MemoryProvider,
    mem_cfg: MemoryConfig | None = None,
    profile: "ProfileLike | None" = None,
) -> list[BaseTool]:
    """The ``memory`` namespace tools bound to ``provider``.

    ``profile`` supplies the run's ``MemoryConfig`` and agent id fallback; a
    ``None`` profile uses agent ``default`` and ``mem_cfg``.
    """
    cfg = mem_cfg or MemoryConfig()
    active: "ProfileLike" = profile if profile is not None else cast("ProfileLike", _DefaultProfile(cfg))

    @tool
    async def search_memory(
        query: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        scope: str = "all",
        k: int = 5,
    ) -> str:
        """Search saved notes and return matching ids with titles and snippets.

        scope="all" (default) searches every memory scope; pass "agent", "user"
        or "project" to search one scope. Ids look like agent:..., user:...,
        project:.... Use read_memory(id) for a note's full text.
        """
        scopes = resolve_scopes(config, active, cfg)
        return await search_text(provider, scopes, query, scope, k)

    @tool
    async def read_memory(
        id: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Read one saved note's full text by its id (agent:..., user:... or project:...)."""
        scopes = resolve_scopes(config, active, cfg)
        return await read_text(provider, scopes, id)

    @tool
    async def save_memory(
        content: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        scope: str = "agent",
        title: str | None = None,
        description: str | None = None,
        type: str | None = None,
        name: str | None = None,
    ) -> str:
        """Save an important fact to long-term memory for future sessions.

        scope="agent" (default) is this agent's memory for this project;
        scope="user" is for identity and preferences that hold for every agent;
        scope="project" is for facts about this repo anyone working here needs.
        Ids look like agent:..., user:..., project:.... For project scope pass a
        short kebab-case name. title and description default to the first line
        of content.
        """
        first_line = content.strip().split("\n", 1)[0]
        draft = MemoryDraft(
            title=first_line[:80] if title is None else title,
            description=first_line[:200] if description is None else description,
            body=content,
            type=type,
            name=name,
        )
        scopes = resolve_scopes(config, active, cfg)
        writable = [s for s in scopes if s.kind in write_kinds(config, cfg)]
        return await save_text(provider, writable, draft, scope, max_body_chars=cfg.max_body_chars)

    @tool
    async def forget_memory(
        id: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Delete a saved note by its id (agent:..., user:... or project:...).

        A note inherited from the main repository of a linked worktree cannot be
        forgotten here; forget it in that repository.
        """
        scopes = resolve_scopes(config, active, cfg)
        writable = [s for s in scopes if s.kind in write_kinds(config, cfg)]
        return await forget_text(provider, writable, id)

    @tool
    async def load_project_memory(
        name: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Load a project note's full text by its name (the names come from the
        project entries in your memory index). Same as read_memory("project:<name>")."""
        scopes = resolve_scopes(config, active, cfg)
        return await read_text(provider, scopes, f"project:{name}")

    return [search_memory, read_memory, save_memory, forget_memory, load_project_memory]


__all__ = [
    "PROVIDER_TIMEOUT_S",
    "find_scope",
    "forget_text",
    "make_memory_tools",
    "read_text",
    "save_text",
    "search_text",
]
