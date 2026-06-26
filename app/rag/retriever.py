"""Vector store retrieval tools for the agent."""

import os
from typing import Annotated, Optional

from langchain_community.vectorstores import VectorStore
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool

from app.core.config import USE_PRODUCTION, DATABASE_URL, get_embeddings

_CACHE: dict[str, Optional[VectorStore]] = {}

_SKILLS_DIR = "./skills"


def _load_vectorstore(collection: str):
    if collection in _CACHE:
        return _CACHE[collection]

    embeddings = get_embeddings()
    vs: Optional[VectorStore] = None

    if USE_PRODUCTION:
        try:
            from langchain_postgres import PGVector

            vs = PGVector(
                embeddings=embeddings,
                collection_name=collection,
                connection=DATABASE_URL,
            )
        except Exception as e:
            print(f"Warning: could not connect to PGVector collection '{collection}': {e}")
    else:
        faiss_path = os.path.join("./data", f"faiss_{collection}")
        if os.path.isdir(faiss_path):
            try:
                from langchain_community.vectorstores import FAISS

                vs = FAISS.load_local(faiss_path, embeddings, allow_dangerous_deserialization=True)
            except Exception as e:
                print(f"Warning: could not load FAISS index '{collection}': {e}")

    _CACHE[collection] = vs
    return vs


def warm_retrieval(collections: tuple[str, ...] = ("tools", "docs", "skills")) -> None:
    """Eagerly load the embedding model + vector indices so the FIRST user-facing
    search (search_tools / search_rag / search_skills) doesn't pay the ~15-20s cold
    model load. Runs a tiny query per collection to warm the encode path, not just
    the FAISS load. Idempotent (embeddings + vectorstores are cached) and fully
    non-fatal — a failure here only forfeits the warmup, it never breaks startup."""
    from loguru import logger

    for collection in collections:
        try:
            vs = _load_vectorstore(collection)
            if vs is not None:
                vs.similarity_search("warmup", k=1)  # forces the embed/encode path
        except Exception as e:  # noqa: BLE001 — warmup is best-effort
            logger.debug("retrieval warmup for '{}' skipped: {}", collection, e)


def warm_retrieval_in_background(
    collections: tuple[str, ...] = ("tools", "docs", "skills"),
):
    """Start ``warm_retrieval`` on a daemon thread and return it. Lets the slow,
    one-time embedding-model load overlap other startup work (e.g. MCP connect)
    instead of landing on the first user turn."""
    import threading

    t = threading.Thread(
        target=warm_retrieval, args=(collections,), daemon=True, name="retrieval-warmup"
    )
    t.start()
    return t


def _safe_name(name: str) -> bool:
    """Return True if name contains no path separators or traversal sequences."""
    return ".." not in name and "/" not in name and "\\" not in name


def _list_skill_refs(skill_name: str) -> list[str]:
    """Return filenames available under skills/<skill_name>/references/ and scripts/."""
    filenames: list[str] = []
    skill_dir = os.path.join(_SKILLS_DIR, skill_name)
    for subdir in ("references", "scripts"):
        subdir_path = os.path.join(skill_dir, subdir)
        if os.path.isdir(subdir_path):
            filenames.extend(
                f for f in os.listdir(subdir_path)
                if not f.startswith(".")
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
        results = vs.similarity_search(query, k=4)
        if not results:
            return "No relevant documents found for this query."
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

        base = os.path.realpath(_SKILLS_DIR)
        for subdir in ("references", "scripts"):
            path = os.path.join(_SKILLS_DIR, skill_name, subdir, filename)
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
