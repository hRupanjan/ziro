"""Vector store retrieval tools for the agent."""

import os
from typing import TYPE_CHECKING, Annotated, Optional

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder

from langchain_community.vectorstores import VectorStore
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from loguru import logger

from ziro.core import config
from ziro.core.config import get_embeddings
from ziro.core.paths import (
    BUNDLED_SKILLS_DIR,
    resolve_workspace_data_dir,
    skill_roots,
)
from ziro.plugins.discovery import enabled_plugin_skill_roots

_CACHE: dict[str, Optional[VectorStore]] = {}

# Cross-encoder reranker: over-fetch by embedding similarity, then reorder by a
# query/passage cross-encoder for sharper top-k. sentence-transformers is already
# a dep (embeddings), so no new install. Lazy singleton — the ~80 MB model loads on
# first use, only when reranking is actually reached (kept off the torch-free
# graph-build path). Set ZIRO_RAG_RERANK=0 to disable.
_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
_RERANKER: "Optional[CrossEncoder]" = None
# Set once a load fails (offline / uncached): later searches skip the retry and
# use embedding order instead of paying a failed load on every call.
_RERANK_FAILED = False


def _rerank_enabled() -> bool:
    return os.getenv("ZIRO_RAG_RERANK", "1") != "0"


def _get_reranker() -> "CrossEncoder":
    # ponytail: unlocked lazy init — a startup race just loads the model twice
    # (harmless); add a lock only if that ever shows up as real cost.
    global _RERANKER, _RERANK_FAILED
    if _RERANK_FAILED:
        raise RuntimeError("reranker unavailable (earlier load failed)")
    if _RERANKER is None:
        try:
            from sentence_transformers import CrossEncoder

            _RERANKER = CrossEncoder(_RERANK_MODEL)
        except Exception:
            _RERANK_FAILED = True
            raise
    return _RERANKER


def schedule_reranker_warm() -> None:
    """Warm the cross-encoder on the embeddings warm thread (after the model loads),
    so the first ``search_rag`` finds it hot instead of paying the ~80 MB cold load
    inline mid-turn — the same "defer, don't degrade" trick the embeddings/tool-index
    warm uses (F24). No-op when reranking is disabled. Torch-free to call: the actual
    ``sentence_transformers`` import happens inside ``_get_reranker`` on the warm
    thread, never here on the build path (F26). Best-effort — the provider's task
    runner swallows/logs a load failure, and ``_rerank`` still fails open at query
    time."""
    if not _rerank_enabled() or _RERANKER is not None or _RERANK_FAILED:
        return
    from ziro.core.embeddings import get_provider

    provider = get_provider()
    if provider.is_ready():
        # schedule_index runs inline once READY, which would load torch on the
        # graph-build thread (subagent spawn, agent switch). Load off-thread instead.
        import threading

        threading.Thread(target=_warm_quiet, name="reranker-warm", daemon=True).start()
        return
    provider.schedule_index(_warm_quiet)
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

# Bundled skills root (kept for back-compat / fallback). Skill lookup now walks
# the layer chain (project ./.ziro/skills → ~/.ziro/skills → bundled), F19b.
_SKILLS_DIR = str(BUNDLED_SKILLS_DIR)


def _skill_roots() -> list[str]:
    """Skill directories, most-specific first: the native layer chain
    (``paths.skill_roots()``, F39) followed by enabled plugins' skill dirs
    (``enabled_plugin_skill_roots()``, F33.1) — one str-view used to resolve a
    skill's files for ``load_skill_ref``."""
    return [str(r) for r in skill_roots()] + [str(r) for r in enabled_plugin_skill_roots()]


def _resolve_skill_root(skill_name: str) -> Optional[str]:
    """The first layer's skills root that actually contains ``skill_name``."""
    for root in _skill_roots():
        if os.path.isdir(os.path.join(root, skill_name)):
            return root
    return None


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
                from langchain_community.vectorstores import FAISS

                vs = FAISS.load_local(faiss_path, embeddings, allow_dangerous_deserialization=True)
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


def _list_skill_refs(skill_name: str) -> list[str]:
    """Return filenames available under skills/<skill_name>/references/ and scripts/.

    Files only: ``load_skill_ref`` reads a file, so a listed subdirectory
    (docx's ``scripts/office``) was an offer it could only refuse."""
    filenames: list[str] = []
    root = _resolve_skill_root(skill_name) or _SKILLS_DIR
    skill_dir = os.path.join(root, skill_name)
    for subdir in ("references", "scripts"):
        subdir_path = os.path.join(skill_dir, subdir)
        if os.path.isdir(subdir_path):
            filenames.extend(
                f for f in os.listdir(subdir_path)
                if not f.startswith(".")
                and os.path.isfile(os.path.join(subdir_path, f))
            )
    return sorted(filenames)


def _scoped_skills(config: Optional[RunnableConfig]) -> Optional[set[str]]:
    """Skill-name allowlist for this run, or ``None`` when unscoped.

    Set by the subagent orchestrator into the child config
    (``configurable.scoped_skills``) from the child profile's ``*.agent.md``
    ``skills:`` list. The top-level agent loop never sets it, so the parent's
    skill access is unchanged — scoping is a subagent-only restriction.
    """
    if not config:
        return None
    scoped = (config.get("configurable", {}) or {}).get("scoped_skills")
    if not scoped:
        return None
    return {str(s) for s in scoped}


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
    from ziro.plugins.discovery import plugin_skill_owners

    try:
        active = _plugin_active_ids(config)
        if active is None:
            return results
        owners = plugin_skill_owners()
        kept = []
        for d in results:
            name = d.metadata.get("skill_name", "")
            owner = owners.get(name)
            if owner is None or owner in active:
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
    from ziro.plugins.discovery import plugin_skill_owners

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

    @tool
    def search_skills(
        query: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Search the skills library for task-specific instructions and capabilities."""
        vs = _load_vectorstore("skills")
        if vs is None:
            return (
                "No skills indexed yet. "
                "Index skills with: python -m skills.loader"
            )
        scope = _scoped_skills(config)
        if scope is not None:
            # Subagent scope: over-fetch then keep only the agent's declared skills.
            raw = vs.similarity_search(query, k=12)
            results = [d for d in raw if d.metadata.get("skill_name") in scope][:3]
            if not results:
                return (
                    "No relevant skills found within your scoped skills: "
                    + ", ".join(sorted(scope))
                    + "."
                )
        else:
            results = vs.similarity_search(query, k=3)
        if not results:
            return "No relevant skills found for this query."

        results = _filter_plugin_skills(results, config)
        if not results:
            return "No relevant skills found for this query."

        content = "\n\n---\n\n".join(d.page_content for d in results)

        # Append available references for each matched skill
        seen: set[str] = set()
        ref_lines: list[str] = []
        for doc in results:
            skill_name = doc.metadata.get("skill_name", "")
            if skill_name and skill_name not in seen:
                seen.add(skill_name)
                refs = _list_skill_refs(skill_name)
                if refs:
                    ref_lines.append(
                        f"Available references for '{skill_name}': "
                        + ", ".join(refs)
                        + f"\n  → Use load_skill_ref(skill_name='{skill_name}', filename='<name>') to load one."
                    )

        if ref_lines:
            content += "\n\n---\n\n" + "\n".join(ref_lines)

        return content

    @tool
    def load_skill_ref(
        skill_name: str,
        filename: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Load a specific reference or script file from a skill directory on demand.

        Use after search_skills() reveals available references for a skill.
        Only load the file(s) relevant to the current task step.
        """
        if not _safe_name(skill_name) or not _safe_name(filename):
            return "Invalid skill_name or filename."

        scope = _scoped_skills(config)
        if scope is not None and skill_name not in scope:
            return (
                f"Skill '{skill_name}' is outside your scoped skills "
                f"({', '.join(sorted(scope))})."
            )

        blocked = _skill_plugin_blocked(skill_name, config)
        if blocked is not None:
            return blocked

        skill_root = _resolve_skill_root(skill_name) or _SKILLS_DIR
        base = os.path.realpath(skill_root)
        for subdir in ("references", "scripts"):
            path = os.path.join(skill_root, skill_name, subdir, filename)
            resolved = os.path.realpath(path)
            if not (resolved == base or resolved.startswith(base + os.sep)):
                return "Invalid path."
            if os.path.isfile(resolved):
                try:
                    with open(resolved, "r", encoding="utf-8") as f:
                        return f.read()
                except Exception as e:
                    return f"Error reading file: {e}"
        available = _list_skill_refs(skill_name)
        hint = f" Available: {', '.join(available)}" if available else ""
        return f"File '{filename}' not found in skill '{skill_name}'.{hint}"

    return [search_rag, search_skills, load_skill_ref]
