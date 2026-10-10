"""Keyword (BM25) index over every SKILL.md, for ``search_skills``.

Discovery is **layered, bottom-to-top** (F39): the roots are every
`skill_roots()` layer, `<proj>/.ziro/skills` → `~/.ziro/skills` → bundled
`skills/`, plus enabled plugins' skill dirs, deduping by skill id so a
project/user skill shadows a bundled one.

The index lives in memory, built on the first search (~0.5 s for ~3800 chunks)
and cached by `skills_fingerprint` (a stat-only sweep, ~40 ms), so an added,
edited or removed skill is picked up by the next search with no reindex step.
It replaced an embedding index whose cold rebuild took ~2 min and blocked every
search behind it; see ``ziro/rag/lexical.py``.
"""

import hashlib
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from langchain_core.documents import Document

if TYPE_CHECKING:
    from ziro.rag.lexical import BM25Index


def collect_skill_documents(
    roots: list[str | Path], *, verbose: bool = True,
) -> list[Document]:
    """Walk ``roots`` (most-specific first) → one Document per SKILL.md.

    A skill id seen in an earlier (more-specific) root shadows the same id in a
    later one, so a project skill overrides a bundled skill of the same name.
    References and scripts are not read here: the index never used them, and the
    agent loads one on demand with ``load_skill_ref``. Pure: filesystem read
    only, no indexing. ``verbose=False`` keeps it silent: the search path runs
    on the TUI's graph thread, which must never write to stdout.
    """
    skill_docs: list[Document] = []
    seen_skills: set[str] = set()

    for root in roots:
        root = str(root)
        if not os.path.isdir(root):
            continue
        for entry in sorted(os.listdir(root)):
            skill_dir = os.path.join(root, entry)
            path = os.path.join(skill_dir, "SKILL.md")
            if not os.path.isfile(path):
                continue
            skill_name = entry
            if skill_name in seen_skills:
                continue  # a more-specific layer already provided this skill
            seen_skills.add(skill_name)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
                skill_docs.append(
                    Document(
                        page_content=content,
                        metadata={"skill_name": skill_name, "source": path, "type": "skill"},
                    )
                )
                if verbose:
                    print(f"Loaded skill: {skill_name}")
            except Exception as e:
                if verbose:
                    print(f"Warning: could not read {path}: {e}")

    return skill_docs


def _indexed_files(roots: list[str | Path]) -> list[tuple[str, str]]:
    """(stable_key, abspath) for every SKILL.md that WOULD be indexed, deduped by
    skill id — most-specific root wins. Mirrors ``collect_skill_documents``
    shadowing, so a shadowed copy is excluded (editing it must not flip the
    fingerprint). References and scripts are left out: they are not indexed, so
    editing one must not trigger a rebuild."""
    out: list[tuple[str, str]] = []
    seen_skills: set[str] = set()
    for root in roots:
        root = str(root)
        if not os.path.isdir(root):
            continue
        for entry in sorted(os.listdir(root)):
            md = os.path.join(root, entry, "SKILL.md")
            if not os.path.isfile(md) or entry in seen_skills:
                continue
            seen_skills.add(entry)
            out.append((f"skill:{entry}", md))
    return out


def skills_fingerprint(roots: list[str | Path]) -> str:
    """A stable content fingerprint (sha256) of the SKILL.md files that would be
    indexed across ``roots`` — path key + size + mtime per file. A stat-only sweep, so it is
    cheap enough to check on every search: unchanged library → identical string →
    the cached index is reused."""
    h = hashlib.sha256()
    for key, path in sorted(_indexed_files(roots)):
        try:
            st = os.stat(path)
        except OSError:
            continue
        h.update(key.encode("utf-8"))
        h.update(f"\0{st.st_size}\0{int(st.st_mtime_ns)}\0".encode("ascii"))
    return h.hexdigest()


_CHUNK_SIZE, _CHUNK_OVERLAP = 1000, 200  # same chunks the embedding index used


@dataclass(frozen=True)
class _Built:
    fingerprint: str
    index: "BM25Index[Document]"
    skills: int  # SKILL.md files behind the index


_lock = threading.Lock()
_built: _Built | None = None


def _default_roots() -> list[str | Path]:
    # F33.1: native layer chain + enabled plugins' skill dirs.
    from ziro.plugins.discovery import combined_skill_roots

    return list(combined_skill_roots())


def _build(roots: list[str | Path], fingerprint: str) -> _Built:
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    from ziro.rag.lexical import BM25Index

    skill_docs = collect_skill_documents(roots, verbose=False)
    chunks = RecursiveCharacterTextSplitter(
        chunk_size=_CHUNK_SIZE, chunk_overlap=_CHUNK_OVERLAP
    ).split_documents(skill_docs)
    # The skill id rides in the text too: "pdf" in pdf-report's name counts.
    index = BM25Index(
        chunks, [f"{d.metadata.get('skill_name', '')} {d.page_content}" for d in chunks]
    )
    return _Built(fingerprint, index, len(skill_docs))


def _current(roots: list[str | Path], *, force: bool) -> tuple[_Built, bool]:
    """(index for ``roots``, whether it was rebuilt by this call)."""
    global _built
    fingerprint = skills_fingerprint(roots)
    with _lock:
        if force or _built is None or _built.fingerprint != fingerprint:
            _built = _build(roots, fingerprint)
            return _built, True
        return _built, False


def skills_index(roots: list[str | Path] | None = None) -> "BM25Index[Document]":
    """The BM25 index over SKILL.md chunks, rebuilt only when the library's
    fingerprint changes. Items are ``Document`` chunks with ``skill_name`` metadata."""
    built, _ = _current(list(roots) if roots is not None else _default_roots(), force=False)
    return built.index


def reindex_skills(force: bool = False, *, roots: list[str | Path] | None = None) -> dict:
    """Build the skills index now (``/reload-skills``, plugin hot-load, the CLI).

    Searches already pick up library changes on their own (fingerprint check);
    this exists to pay the build up front and report counts. ``force`` rebuilds
    even when the fingerprint matches. Returns ``status`` ("rebuilt"/"skipped"),
    ``skills`` (SKILL.md files), ``chunks`` and ``roots``."""
    roots = list(roots) if roots is not None else _default_roots()
    built, rebuilt = _current(roots, force=force)
    return {
        "status": "rebuilt" if rebuilt else "skipped",
        "skills": built.skills,
        "chunks": len(built.index),
        "roots": len(roots),
    }


if __name__ == "__main__":
    res = reindex_skills(force=True)
    print(f"Indexed {res['chunks']} chunks from {res['skills']} skills across {res['roots']} root(s).")
