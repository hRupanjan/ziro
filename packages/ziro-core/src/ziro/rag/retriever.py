"""Vector store retrieval tools for the agent."""

import os
from typing import TYPE_CHECKING, Annotated, Optional

if TYPE_CHECKING:
    from ziro.core.embeddings import OnnxCrossEncoder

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


def _skill_files(skill_dir: str) -> list[str]:
    """Every file under ``skill_dir`` as a ``/`` path relative to it, skipping
    hidden and skipped dirs, hidden files, and the top-level SKILL.md."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(skill_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS]
        rel_dir = os.path.relpath(dirpath, skill_dir).replace("\\", "/")
        for f in filenames:
            if f.startswith(".") or (rel_dir == "." and f == "SKILL.md"):
                continue
            out.append(f if rel_dir == "." else f"{rel_dir}/{f}")
    return out


def _list_skill_refs(skill_name: str) -> list[str]:
    """Return the files ``load_skill_ref`` can load for ``skill_name``: a bare
    name for one next to SKILL.md or directly in references/ or scripts/, else
    its path from the skill folder.

    Files only: ``load_skill_ref`` reads a file, so a directory (docx's
    ``scripts/office``) was an offer it could only refuse. Likewise only
    extensions allowed by ``skills.ref_extensions`` are listed, and SKILL.md
    itself is left out (``search_skills`` already returned it)."""
    from ziro.core.resources import skill_ref_extensions

    exts = skill_ref_extensions()
    root = _resolve_skill_root(skill_name) or _SKILLS_DIR
    names: set[str] = set()
    for rel in _skill_files(os.path.join(root, skill_name)):
        head, _, tail = rel.rpartition("/")
        if _ref_allowed(tail, exts):
            names.add(tail if head in _REF_SUBDIRS else rel)
    return sorted(names)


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
        from ziro.skills.loader import skills_index

        index = skills_index()
        if not len(index):
            return "No skills found in the skill library."
        scope = _scoped_skills(config)
        if scope is not None:
            # Subagent scope: over-fetch then keep only the agent's declared skills.
            raw = index.search(query, k=12)
            results = [d for d in raw if d.metadata.get("skill_name") in scope][:3]
            if not results:
                return (
                    "No relevant skills found within your scoped skills: "
                    + ", ".join(sorted(scope))
                    + "."
                )
        else:
            results = index.search(query, k=3)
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
                    more = len(refs) - _MAX_LISTED_REFS
                    ref_lines.append(
                        f"Available references for '{skill_name}': "
                        + ", ".join(refs[:_MAX_LISTED_REFS])
                        + (f" (+{more} more)" if more > 0 else "")
                        + f"\n  → Use load_skill_ref(skill_name='{skill_name}', "
                        "filename='<name or path as listed>') to load one."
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
        """Load a specific reference or script file from a skill on demand.

        ``filename`` is a name or path exactly as search_skills() listed it: a bare
        name for a file next to SKILL.md or in references/ or scripts/, else its
        path from the skill folder (e.g. 'reference/components.md').
        Only load the file(s) relevant to the current task step.
        """
        parts = _ref_parts(filename)
        if not _safe_name(skill_name) or parts is None:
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

        from ziro.core.resources import skill_ref_extensions

        exts = skill_ref_extensions()
        if not _ref_allowed(parts[-1], exts):
            shown = sorted(e or "(no extension)" for e in exts)
            return (
                f"File type of '{filename}' is not allowed (skills.ref_extensions: "
                f"{', '.join(shown) or 'none'})."
            )

        skill_root = _resolve_skill_root(skill_name) or _SKILLS_DIR
        skill_dir = os.path.join(skill_root, skill_name)
        base = os.path.realpath(skill_dir)
        for subdir in _REF_SUBDIRS:
            path = os.path.join(skill_dir, subdir, *parts)
            resolved = os.path.realpath(path)
            # A symlink inside the skill must not lead out of it.
            if not resolved.startswith(base + os.sep):
                return "Invalid path."
            if os.path.isfile(resolved):
                try:
                    with open(resolved, "r", encoding="utf-8") as f:
                        return f.read()
                except Exception as e:
                    return f"Error reading file: {e}"
        available = _list_skill_refs(skill_name)[:_MAX_LISTED_REFS]
        hint = f" Available: {', '.join(available)}" if available else ""
        return f"File '{filename}' not found in skill '{skill_name}'.{hint}"

    return [search_rag, search_skills, load_skill_ref]
