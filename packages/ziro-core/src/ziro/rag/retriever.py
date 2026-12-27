"""Vector store retrieval tools for the agent."""

from __future__ import annotations

import difflib
import os
import pickle
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Annotated, Optional

if TYPE_CHECKING:
    from langchain_core.embeddings import Embeddings

    from ziro.core.embeddings import OnnxCrossEncoder
    from ziro.sources import SkillLibrary

from langchain_community.vectorstores import VectorStore
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolArg, tool
from langgraph.prebuilt import InjectedState
from loguru import logger

from ziro.core import config
from ziro.core.config import get_embeddings
from ziro.core.paths import resolve_workspace_data_dir

_CACHE: dict[str, Optional[VectorStore]] = {}

# Cross-encoder reranker: over-fetch by embedding similarity, then reorder by a
# query/passage cross-encoder for sharper top-k. Runs on onnxruntime (no torch),
# like the embeddings. Lazy singleton: the ~90 MB model loads on first use or on
# the warm thread, never on the graph-build path. Set ZIRO_RAG_RERANK=0 to disable.
_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
_RERANKER: "Optional[OnnxCrossEncoder]" = None
# Set once a load fails (offline / uncached): later searches skip the retry and
# use embedding order instead of paying a failed load on every call.
_RERANK_FAILED = False


def _rerank_enabled() -> bool:
    return os.getenv("ZIRO_RAG_RERANK", "1") != "0"


def _get_reranker() -> "OnnxCrossEncoder":
    # ponytail: unlocked lazy init — a startup race just loads the model twice
    # (harmless); add a lock only if that ever shows up as real cost.
    global _RERANKER, _RERANK_FAILED
    if _RERANK_FAILED:
        raise RuntimeError("reranker unavailable (earlier load failed)")
    if _RERANKER is None:
        try:
            from ziro.core.embeddings import OnnxCrossEncoder

            _RERANKER = OnnxCrossEncoder(_RERANK_MODEL)
        except Exception:
            _RERANK_FAILED = True
            raise
    return _RERANKER


def schedule_reranker_warm() -> None:
    """Warm the cross-encoder on the embeddings warm thread (after the model loads),
    so the first ``search_rag`` finds it hot instead of paying the ~90 MB cold load
    inline mid-turn — the same "defer, don't degrade" trick the embeddings/tool-index
    warm uses (F24). No-op when reranking is disabled. Cheap to call: the model load
    happens inside ``_get_reranker`` on the warm thread, never here on the build
    path (F26). Best-effort — the provider's task
    runner swallows/logs a load failure, and ``_rerank`` still fails open at query
    time."""
    if not _rerank_enabled() or _RERANKER is not None or _RERANK_FAILED:
        return
    from ziro.core.embeddings import get_provider

    provider = get_provider()
    provider.schedule_index(_warm_quiet)  # always off-thread, even once READY
    provider.start_warming()


def _warm_quiet() -> None:
    try:
        _get_reranker()
    except Exception as exc:  # noqa: BLE001 — _rerank fails open on the flag
        logger.warning("reranker load failed; search_rag keeps embedding order: {}", exc)


def _rerank(query: str, docs: list, top_k: int) -> list:
    """Reorder ``docs`` by cross-encoder relevance to ``query`` and keep the top
    ``top_k``. Fails OPEN: if reranking is disabled, there is nothing to rerank, or
    the model can't load (offline / uncached), the embedding order is returned
    untouched — a retrieval must never break a turn (mirrors the embeddings-provider
    degrade-don't-crash posture)."""
    if not docs or not _rerank_enabled():
        return docs[:top_k]
    try:
        reranker = _get_reranker()
        scores = reranker.predict([(query, d.page_content) for d in docs])
        order = sorted(range(len(docs)), key=lambda i: scores[i], reverse=True)
        return [docs[i] for i in order[:top_k]]
    except Exception:  # noqa: BLE001 — fail open: reranker never breaks a turn
        return docs[:top_k]

def _skill_library(config: Optional[RunnableConfig]) -> SkillLibrary:
    from ziro.sources.skills import SkillLibrary

    configurable = (config or {}).get("configurable", {}) or {}
    library = configurable.get("skill_library")
    if isinstance(library, SkillLibrary):
        return library
    from ziro.sources import skills as _skills

    return _skills.default_skill_library()


def resolve_skill_library(config: Optional[RunnableConfig]) -> SkillLibrary:
    """The skill library this call must resolve against: ``configurable[
    "skill_library"]`` when the run config carries one (an agent's host library,
    or a child's scoped view), else the ambient default singleton. Public alias
    of ``_skill_library`` (the context provider imports this)."""
    return _skill_library(config)


# The skill tools bound as CORE in a non-legacy skill_discovery mode (4.1): the
# set is fixed whatever "auto" resolves to, so the tool schema never changes when
# skills come and go.
SKILL_CORE_TOOLS: tuple[str, ...] = ("rag:search_skills", "rag:load_skill", "rag:load_skill_ref")


def pinned_skill_ids(state: Mapping[str, object]) -> "frozenset[str] | None":
    """The turn's pinned skill ids (``state["context"]["skills"]["ids"]``, written
    by the context node at turn start), or ``None`` when this turn has no pin and
    the legacy per-call cadence applies."""
    ctx = state.get("context")
    if not isinstance(ctx, Mapping):
        return None
    pin = ctx.get("skills")
    if not isinstance(pin, Mapping):
        return None
    ids = pin.get("ids")
    if not isinstance(ids, (list, tuple, set, frozenset)):
        return None
    return frozenset(str(item) for item in ids)


_Loaded = Optional[dict[str, list[str]]]


def _loaded(*skill_ids: str) -> dict[str, list[str]]:
    """The tool-message artifact that says a skill read really succeeded (D35 hook registration reads it)."""
    return {"skills_loaded": list(dict.fromkeys(skill_ids))}


def pin_refusal(
    skill_id: str, pinned: "frozenset[str] | None", current: Collection[str]
) -> Optional[str]:
    """The turn-pinning refusal for ``skill_id`` (4.3), or ``None`` to proceed.
    Nothing changes mid-turn: a skill removed since the turn started reports so,
    and a skill added since appears next turn."""
    if pinned is None:
        return None
    if skill_id in pinned and skill_id not in current:
        return f"skill '{skill_id}' was removed after this turn started"
    if skill_id in current and skill_id not in pinned:
        return f"skill '{skill_id}' is not available yet; it will appear next turn"
    return None


_INDEX_TYPES = {("langchain_community.docstore.in_memory", "InMemoryDocstore"),
                ("langchain_core.documents.base", "Document")}


class _IndexUnpickler(pickle.Unpickler):
    """Reads the pickle ``FAISS.save_local`` writes and nothing else. The index lives in the project
    folder, so a cloned repo can ship one, and a plain unpickle would run code it chose."""

    def find_class(self, module: str, name: str) -> object:
        if (module, name) not in _INDEX_TYPES:
            raise pickle.UnpicklingError(f"{module}.{name} does not belong in a document index")
        return super().find_class(module, name)


def _load_faiss(folder: str, embeddings: "Embeddings") -> "VectorStore":
    """``FAISS.load_local`` with :class:`_IndexUnpickler`."""
    import faiss
    from langchain_community.vectorstores import FAISS

    with open(os.path.join(folder, "index.pkl"), "rb") as f:
        docstore, ids = _IndexUnpickler(f).load()
    return FAISS(embeddings, faiss.read_index(os.path.join(folder, "index.faiss")), docstore, ids)


def _load_vectorstore(collection: str):
    if collection in _CACHE:
        return _CACHE[collection]

    embeddings = get_embeddings()
    vs: Optional[VectorStore] = None

    if config.use_production():
        try:
            from langchain_postgres import PGVector

            vs = PGVector(
                embeddings=embeddings,
                collection_name=collection,
                connection=config.get_database_url(),
            )
        except Exception as e:
            print(f"Warning: could not connect to PGVector collection '{collection}': {e}")
    else:
        faiss_path = os.path.join(str(resolve_workspace_data_dir()), f"faiss_{collection}")
        if os.path.isdir(faiss_path):
            try:
                vs = _load_faiss(faiss_path, embeddings)
            except Exception as e:
                print(f"Warning: could not load FAISS index '{collection}': {e}")

    _CACHE[collection] = vs
    return vs


def invalidate(collection: str) -> None:
    """Drop the cached vectorstore for ``collection`` (F40) so the next
    ``_load_vectorstore`` re-reads the freshly-rebuilt index from disk. A no-op
    when nothing is cached — safe to call after any reindex."""
    _CACHE.pop(collection, None)


def rag_has_documents() -> bool:
    """True when the ``docs`` corpus has been indexed — used to decide whether to
    bind ``search_rag`` at all (an empty index just wastes a turn on "No documents
    indexed yet", which the model reflexively calls anyway).

    TORCH-FREE by design: a filesystem/env check only. It must NOT call
    ``get_embeddings()``/``_load_vectorstore()`` because it runs on the torch-free
    graph-build path (F26). Dev/FAISS: the ``faiss_docs`` directory exists once
    ``python -m ziro.rag.indexer <path>`` has run. Prod/PGVector: emptiness isn't
    cheap to check without a query, so assume present (don't gate)."""
    if config.use_production():
        return True
    faiss_path = os.path.join(str(resolve_workspace_data_dir()), "faiss_docs")
    return os.path.isdir(faiss_path)


# F24: the standalone retrieval warmup was superseded by EmbeddingsProvider — the
# model is warmed on the provider's daemon thread at launch, and _load_vectorstore
# blocks-until-ready through get_embeddings(), so the first search waits for the real
# index rather than paying a cold load or degrading. (was warm_retrieval[_in_background])


def _safe_name(name: str) -> bool:
    """Return True if name contains no path separators or traversal sequences."""
    return ".." not in name and "/" not in name and "\\" not in name


# Where a bare filename is looked up, in order: the skill folder itself (siblings
# of SKILL.md, e.g. pptx's editing.md, which SKILL.md links by bare name), then
# references/ and scripts/. A name in several resolves to the first. Files deeper
# down are addressed by their path from the skill folder (mintlify's
# reference/components.md, docx's scripts/office/unpack.py).
_REF_SUBDIRS = ("", "references", "scripts")
# Never offered or loaded: build/cache output, not something a skill author wrote.
_SKIP_DIRS = frozenset({"__pycache__", "node_modules"})
# search_skills lists at most this many files per matched skill; the rest are
# still loadable by path.
_MAX_LISTED_REFS = 60


def _ref_allowed(filename: str, exts: frozenset[str]) -> bool:
    return os.path.splitext(filename)[1].lower() in exts


def _ref_parts(filename: str) -> list[str] | None:
    """``filename`` split into path segments, or None when it is not a safe path
    relative to the skill folder: absolute, a drive, ``..``, an empty segment, a
    hidden segment (``.git``, ``.env``) or a skipped dir (``__pycache__``)."""
    rel = filename.replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel:
        return None
    parts = rel.split("/")
    for p in parts:
        if not p or p == ".." or p.startswith(".") or p in _SKIP_DIRS:
            return None
    return parts


def _list_skill_refs(library: SkillLibrary, skill_name: str) -> list[str]:
    """Return the files ``load_skill_ref`` can load for ``skill_name``: a bare
    name for one next to SKILL.md or directly in references/ or scripts/, else
    its path from the skill folder.

    Files only: ``load_skill_ref`` reads a file, so a directory (docx's
    ``scripts/office``) was an offer it could only refuse. Likewise only
    extensions allowed by ``skills.ref_extensions`` are listed, and SKILL.md
    itself is left out (``search_skills`` already returned it)."""
    names: set[str] = set()
    try:
        refs = library.ref_files(skill_name)
    except KeyError:
        return []
    for rel in refs:
        head, _, tail = rel.rpartition("/")
        if _ref_allowed(tail, library.ref_extensions()):
            names.add(tail if head in _REF_SUBDIRS else rel)
    return sorted(names)


def _plugin_active_ids(config: Optional[RunnableConfig]) -> Optional[set[str]]:
    """The active plugin-id set for this run, or None when there are no plugin
    skills at all (skip filtering entirely)."""
    from ziro.plugins.discovery import active_ids_from_configurable, plugin_skill_owners

    if not plugin_skill_owners():
        return None
    configurable = (config or {}).get("configurable", {}) or {}
    return active_ids_from_configurable(configurable)


def _filter_plugin_skills(results: list, config: Optional[RunnableConfig]) -> list:
    """Drop hits whose owning plugin is inactive for this thread. Native skills
    (not owned by any plugin) always pass. Fails OPEN: any plugin-layer error
    degrades to no filtering — ``search_skills`` is a core tool bound every turn,
    so a plugin-layer failure must never raise into a turn."""
    from ziro.plugins.discovery import plugin_skill_config_block, plugin_skill_owners, skill_scan_pass

    try:
        active = _plugin_active_ids(config)
        if active is None:
            return results
        # plugin_skill_config_block rescans every plugin per hit; one pass shares the scan.
        with skill_scan_pass():
            owners = plugin_skill_owners()
            kept = []
            for d in results:
                name = d.metadata.get("skill_name", "")
                owner = owners.get(name)
                if owner is None or (owner in active and plugin_skill_config_block(name) is None):
                    kept.append(d)
        return kept
    except Exception:  # noqa: BLE001 — fail open: plugin layer never breaks a turn
        return results


def _skill_plugin_blocked(
    skill_name: str, config: Optional[RunnableConfig]
) -> Optional[str]:
    """A decline message when ``skill_name`` is owned by a plugin that is NOT active
    for this thread, else ``None`` (native skills and active-owned skills pass).
    Shared by ``search_skills`` (via ``_filter_plugin_skills``) and ``load_skill_ref``
    so a deactivated plugin's files can't be read directly. Fails OPEN: any
    plugin-layer error degrades to allow (returns ``None``)."""
    from ziro.plugins.discovery import plugin_skill_config_block, plugin_skill_owners

    try:
        active = _plugin_active_ids(config)
        if active is None:
            return None
        owner = plugin_skill_owners().get(skill_name)
        if owner is not None and owner not in active:
            return (
                f"Skill '{skill_name}' belongs to plugin '{owner}', "
                f"which is not active in this thread."
            )
        block = plugin_skill_config_block(skill_name)
        if block:
            return f"Skill '{skill_name}' is unavailable: {block}"
        return None
    except Exception:  # noqa: BLE001 — fail open: plugin layer never breaks a turn
        return None


def make_rag_tools() -> list:
    @tool
    def search_rag(query: str) -> str:
        """Search the knowledge base for relevant information to answer the user's question."""
        vs = _load_vectorstore("docs")
        if vs is None:
            return (
                "No documents indexed yet. "
                "Index documents with: python -m rag.indexer <path>"
            )
        # Over-fetch a candidate pool by embedding similarity, then cross-encoder
        # rerank down to the 4 we actually return (fails open to embedding order).
        results = vs.similarity_search(query, k=20)
        if not results:
            return "No relevant documents found for this query."
        results = _rerank(query, results, top_k=4)
        return "\n\n---\n\n".join(d.page_content for d in results)

    return [search_rag, *make_skill_tools()]


def render_skill_refs(library: SkillLibrary, skill_id: str) -> str:
    """One skill's reference line: the files ``load_skill_ref`` can load, plus the
    call hint. Empty when the skill ships no loadable reference. Extracted from
    ``search_skills`` so ``load_skill`` prints the same line verbatim."""
    refs = _list_skill_refs(library, skill_id)
    if not refs:
        return ""
    more = len(refs) - _MAX_LISTED_REFS
    return (
        f"Available references for '{skill_id}': "
        + ", ".join(refs[:_MAX_LISTED_REFS])
        + (f" (+{more} more)" if more > 0 else "")
        + f"\n  → Use load_skill_ref(skill_name='{skill_id}', filename='<name or path as listed>') to load one."
    )


def make_skill_tools() -> list[BaseTool]:
    @tool(response_format="content_and_artifact")
    def search_skills(
        query: str,
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> tuple[str, _Loaded]:
        """Search the skills library for task-specific instructions and capabilities."""
        library = _skill_library(config)
        pinned = pinned_skill_ids(state)
        refresh = pinned is None
        if library.stats(refresh=refresh)["chunks"] == 0:
            return "No skills found in the skill library.", None
        hits = library.search(query, k=3, refresh=refresh)
        if pinned is not None:
            hits = [hit for hit in hits if hit.skill_id in pinned]
        if not hits:
            if library.scope is not None:
                return "No relevant skills found within your scoped skills: " + ", ".join(sorted(library.scope)) + ".", None
            return "No relevant skills found for this query.", None
        metas = {m.skill_id: m for m in library.catalog(refresh=refresh)}
        hits = [hit for hit in hits if not (
            (meta := metas.get(hit.skill_id)) is not None
            and meta.origin == "plugin"
            and _skill_plugin_blocked(hit.skill_id, config) is not None
        )]
        if not hits:
            return "No relevant skills found for this query.", None
        content = "\n\n---\n\n".join(hit.text for hit in hits)
        seen: set[str] = set()
        ref_lines: list[str] = []
        for hit in hits:
            if hit.skill_id in seen:
                continue
            seen.add(hit.skill_id)
            refs = render_skill_refs(library, hit.skill_id)
            if refs:
                ref_lines.append(refs)
        return content + ("\n\n---\n\n" + "\n".join(ref_lines) if ref_lines else ""), _loaded(*(h.skill_id for h in hits))

    @tool(response_format="content_and_artifact")
    def load_skill_ref(
        skill_name: str,
        filename: str,
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> tuple[str, _Loaded]:
        """Load a specific reference or script file from a skill on demand.

        ``filename`` is a name or path exactly as search_skills() listed it: a bare
        name for a file next to SKILL.md or in references/ or scripts/, else its
        path from the skill folder (e.g. 'reference/components.md').
        Only load file(s) relevant to current task step.
        """
        from ziro.sources.base import UnsafePathError

        library = _skill_library(config)
        pinned = pinned_skill_ids(state)
        metas = {m.skill_id: m for m in library.catalog(refresh=pinned is None)}
        refusal = pin_refusal(skill_name, pinned, set(metas))
        if refusal is not None:
            return refusal, None
        parts = _ref_parts(filename)
        if not _safe_name(skill_name) or parts is None:
            return "Invalid skill_name or filename.", None
        if library.scope is not None and skill_name not in library.scope:
            return f"Skill '{skill_name}' is outside your scoped skills ({', '.join(sorted(library.scope))}).", None
        meta = metas.get(skill_name)
        if meta is not None and meta.origin == "plugin":
            blocked = _skill_plugin_blocked(skill_name, config)
            if blocked is not None:
                return blocked, None
        _note_skill_run(config, skill_name)  # D56: a plugin monitor may wait for this skill
        exts = library.ref_extensions()
        if not _ref_allowed(parts[-1], exts):
            shown = sorted(e or "(no extension)" for e in exts)
            return f"File type of '{filename}' is not allowed (skills.ref_extensions: {', '.join(shown) or 'none'}).", None
        for subdir in _REF_SUBDIRS:
            path = "/".join(part for part in (subdir, *parts) if part)
            try:
                return library.read(skill_name, path), _loaded(skill_name)
            except FileNotFoundError:
                continue
            except KeyError:
                break
            except UnsafePathError:
                return "Invalid path.", None
            except Exception as exc:
                return f"Error reading file: {exc}", None
        available = _list_skill_refs(library, skill_name)[:_MAX_LISTED_REFS]
        hint = f" Available: {', '.join(available)}" if available else ""
        return f"File '{filename}' not found in skill '{skill_name}'.{hint}", None

    return [search_skills, load_skill_ref]


def _note_skill_run(config: "RunnableConfig | None", skill_id: str) -> None:
    """D56: record a skill run so a plugin monitor ``when: on-skill-invoke:<skill>``
    starts at the next turn start. Sync tools cannot start processes; record only.

    Never raises: a monitor is a convenience, not a reason to fail a tool call."""
    try:
        tid = ((config or {}).get("configurable") or {}).get("thread_id")
        if not tid:
            return
        from ziro.plugins.monitors import get_monitor_manager

        get_monitor_manager().note_skill_run(str(tid), skill_id)
    except Exception:  # noqa: BLE001 - a broken monitor manager never fails a tool
        logger.debug("the skill run of {} could not be noted", skill_id)


def make_load_skill_tool() -> BaseTool:
    """The ``load_skill`` tool (4.2): a skill's full SKILL.md plus its reference
    line. Bound as core only in a non-legacy ``skill_discovery`` mode."""

    @tool(response_format="content_and_artifact")
    def load_skill(
        skill_id: str,
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> tuple[str, _Loaded]:
        """Load a skill's full instructions by id. Use the skills context (or
        search_skills) to pick the id first, then load it before producing an
        artifact."""
        library = _skill_library(config)
        pinned = pinned_skill_ids(state)
        metas = library.catalog(refresh=pinned is None)
        current = {m.skill_id for m in metas}
        refusal = pin_refusal(skill_id, pinned, current)
        if refusal is not None:
            return refusal, None
        meta = next((m for m in metas if m.skill_id == skill_id), None)
        if meta is not None and meta.origin == "plugin":
            blocked = _skill_plugin_blocked(skill_id, config)
            if blocked is not None:
                return blocked, None
        near = difflib.get_close_matches(skill_id, sorted(current), n=5, cutoff=0.3)

        def _unknown() -> tuple[str, _Loaded]:
            return f"Unknown skill '{skill_id}'. Nearest: {', '.join(near) or 'none'}.", None

        if meta is None:
            return _unknown()
        _note_skill_run(config, skill_id)  # D56: a plugin monitor may wait for this skill
        try:
            body = library.read(skill_id, "SKILL.md")
        except (KeyError, FileNotFoundError):
            return _unknown()
        footer = render_skill_refs(library, skill_id)
        return body + ("\n\n---\n\n" + footer if footer else ""), _loaded(skill_id)

    return load_skill
