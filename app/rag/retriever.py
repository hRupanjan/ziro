"""Vector store retrieval tools for the agent."""

import os
from typing import Optional

from langchain_community.vectorstores import VectorStore
from langchain_core.tools import tool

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
    def search_skills(query: str) -> str:
        """Search the skills library for task-specific instructions and capabilities."""
        vs = _load_vectorstore("skills")
        if vs is None:
            return (
                "No skills indexed yet. "
                "Index skills with: python -m skills.loader"
            )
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
    def load_skill_ref(skill_name: str, filename: str) -> str:
        """Load a specific reference or script file from a skill directory on demand.

        Use after search_skills() reveals available references for a skill.
        Only load the file(s) relevant to the current task step.
        """
        if not _safe_name(skill_name) or not _safe_name(filename):
            return "Invalid skill_name or filename."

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
