"""Index all SKILL.md files in the skills directory into the vector store.

Discovery is **layered, bottom-to-top** (F39): `load_all_skills_layered()` walks
every `skill_roots()` layer — `<proj>/.ziro/skills` → `~/.ziro/skills` → bundled
`skills/` — deduping by skill id so a project/user skill shadows a bundled one.
`collect_skill_documents(roots)` is the torch-free half (build the Document list);
the embedding/index call lives in `index_raw_documents` (imported lazily).
"""

import hashlib
import os
import shutil
from pathlib import Path

from langchain_core.documents import Document

_REF_EXTENSIONS = {".md"}
_SCRIPT_EXTENSIONS = {".py", ".sh"}

# Sidecar next to faiss_skills recording the fingerprint the index was built from.
_FINGERPRINT_FILE = "faiss_skills.fingerprint"


def collect_skill_documents(
    roots: list[str | Path],
) -> tuple[list[Document], list[Document]]:
    """Walk ``roots`` (most-specific first) → (skill_docs, ref_docs).

    A skill id / (skill id, reference filename) seen in an earlier (more-specific)
    root shadows the same id in a later one, so a project skill overrides a
    bundled skill of the same name. Pure: filesystem read only, no indexing.
    """
    skill_docs: list[Document] = []
    ref_docs: list[Document] = []
    seen_skills: set[str] = set()
    seen_refs: set[tuple[str, str]] = set()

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
                print(f"Loaded skill: {skill_name}")
            except Exception as e:
                print(f"Warning: could not read {path}: {e}")

            # Index references/ and scripts/ sibling directories
            for subdir, ref_type, extensions in [
                ("references", "reference", _REF_EXTENSIONS),
                ("scripts", "script", _SCRIPT_EXTENSIONS),
            ]:
                subdir_path = os.path.join(skill_dir, subdir)
                if not os.path.isdir(subdir_path):
                    continue
                for ref_file in os.listdir(subdir_path):
                    ext = os.path.splitext(ref_file)[1].lower()
                    if ext not in extensions:
                        continue
                    if (skill_name, ref_file) in seen_refs:
                        continue
                    seen_refs.add((skill_name, ref_file))
                    ref_path = os.path.join(subdir_path, ref_file)
                    try:
                        with open(ref_path, "r", encoding="utf-8") as f:
                            ref_content = f.read()
                        ref_docs.append(
                            Document(
                                page_content=ref_content,
                                metadata={
                                    "skill_name": skill_name,
                                    "ref_type": ref_type,
                                    "filename": ref_file,
                                    "source": ref_path,
                                },
                            )
                        )
                        print(f"  Loaded {ref_type}: {skill_name}/{subdir}/{ref_file}")
                    except Exception as e:
                        print(f"Warning: could not read {ref_path}: {e}")

    return skill_docs, ref_docs


def _indexed_files(roots: list[str | Path]) -> list[tuple[str, str]]:
    """(stable_key, abspath) for every file that WOULD be indexed, deduped by
    skill id (SKILL.md) and (skill id, ref filename) — most-specific root wins.
    Mirrors ``collect_skill_documents`` shadowing, so a shadowed copy is excluded
    (editing it must not flip the fingerprint)."""
    out: list[tuple[str, str]] = []
    seen_skills: set[str] = set()
    seen_refs: set[tuple[str, str]] = set()
    for root in roots:
        root = str(root)
        if not os.path.isdir(root):
            continue
        for entry in sorted(os.listdir(root)):
            skill_dir = os.path.join(root, entry)
            md = os.path.join(skill_dir, "SKILL.md")
            if not os.path.isfile(md) or entry in seen_skills:
                continue
            seen_skills.add(entry)
            out.append((f"skill:{entry}", md))
            for subdir, extensions in (
                ("references", _REF_EXTENSIONS),
                ("scripts", _SCRIPT_EXTENSIONS),
            ):
                subdir_path = os.path.join(skill_dir, subdir)
                if not os.path.isdir(subdir_path):
                    continue
                for ref_file in sorted(os.listdir(subdir_path)):
                    if os.path.splitext(ref_file)[1].lower() not in extensions:
                        continue
                    if (entry, ref_file) in seen_refs:
                        continue
                    seen_refs.add((entry, ref_file))
                    out.append((f"ref:{entry}/{ref_file}", os.path.join(subdir_path, ref_file)))
    return out


def skills_fingerprint(roots: list[str | Path]) -> str:
    """A stable content fingerprint (sha256) of the skills that would be indexed
    across ``roots`` — path key + size + mtime per file. Torch-free (os.stat only)
    so the auto-reload gate (F40) is a cheap disk sweep. Unchanged library →
    identical string → reindex skipped."""
    h = hashlib.sha256()
    for key, path in sorted(_indexed_files(roots)):
        try:
            st = os.stat(path)
        except OSError:
            continue
        h.update(key.encode("utf-8"))
        h.update(f"\0{st.st_size}\0{int(st.st_mtime_ns)}\0".encode("ascii"))
    return h.hexdigest()


def _fingerprint_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / _FINGERPRINT_FILE


def _read_fingerprint(data_dir: str | Path) -> str:
    try:
        return _fingerprint_path(data_dir).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _write_fingerprint(data_dir: str | Path, fingerprint: str) -> None:
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    _fingerprint_path(data_dir).write_text(fingerprint, encoding="utf-8")


def needs_reindex(roots: list[str | Path], data_dir: str | Path) -> bool:
    """True when the on-disk skills index is stale vs. the current library (F40):
    a fingerprint mismatch, or a matching fingerprint whose FAISS index dir is
    gone. Torch-free — the auto-reload gate calls this before touching torch."""
    if _read_fingerprint(data_dir) != skills_fingerprint(list(roots)):
        return True
    return not (Path(data_dir) / "faiss_skills").is_dir()


def _index_collection(docs: list[Document], collection: str, data_dir: str) -> int:
    """Embed + write one collection into ``data_dir``, **atomically** for FAISS
    (build in a temp dir, then rename-swap) so a concurrent ``search_skills``
    never reads a half-written index. Prod/PGVector rebuilds the named collection
    (pre_delete). Torch-heavy — injected as a seam so the orchestrator is testable
    torch-free."""
    if not docs:
        return 0
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    from ziro.core import config
    from ziro.core.config import get_embeddings

    splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
    splits = splitter.split_documents(docs)
    embeddings = get_embeddings()

    if config.use_production():
        from langchain_postgres import PGVector

        PGVector.from_documents(
            documents=splits,
            embedding=embeddings,
            collection_name=collection,
            connection=config.get_database_url(),
            pre_delete_collection=True,
        )
        return len(splits)

    from langchain_community.vectorstores import FAISS

    os.makedirs(data_dir, exist_ok=True)
    final = os.path.join(data_dir, f"faiss_{collection}")
    tmp = final + ".__tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    FAISS.from_documents(splits, embeddings).save_local(tmp)
    if os.path.isdir(final):  # rename-swap: move current aside, new in, drop old
        old = final + ".__old"
        shutil.rmtree(old, ignore_errors=True)
        os.replace(final, old)
        os.replace(tmp, final)
        shutil.rmtree(old, ignore_errors=True)
    else:
        os.replace(tmp, final)
    return len(splits)


def reindex_skills(
    force: bool = False,
    *,
    data_dir: str | Path | None = None,
    roots: list[str | Path] | None = None,
    index_fn=None,
    invalidate_fn=None,
) -> dict:
    """Rebuild the layered skills index for one workspace (F40, Option A).

    Fingerprint-gated: with ``force=False`` an unchanged library is a no-op
    (``status="skipped"``, no embed). Otherwise it collects across ``roots``,
    (re)writes the ``skills``/``skill_refs`` collections into ``data_dir``, records
    the fingerprint, and invalidates the retriever cache so the next
    ``search_skills`` reloads. ``index_fn``/``invalidate_fn`` are injectable seams
    (defaults do the real torch work) so the gate/flow is testable torch-free.
    """
    if data_dir is None:
        from ziro.core.paths import resolve_workspace_data_dir

        data_dir = resolve_workspace_data_dir()
    if roots is None:
        # F33.1: native layer chain + enabled plugins' skill dirs, so a reindex
        # (manual /reload-skills or launch auto) surfaces plugin skills too.
        from ziro.plugins.discovery import combined_skill_roots

        roots = list(combined_skill_roots())
    roots = list(roots)
    data_dir = Path(data_dir)

    if not force and not needs_reindex(roots, data_dir):
        return {"status": "skipped", "skills": 0, "refs": 0, "roots": len(roots)}

    if index_fn is None:
        index_fn = _index_collection
    if invalidate_fn is None:
        from ziro.rag.retriever import invalidate as invalidate_fn

    skill_docs, ref_docs = collect_skill_documents(roots)
    n_skills = index_fn(skill_docs, "skills", str(data_dir)) if skill_docs else 0
    n_refs = index_fn(ref_docs, "skill_refs", str(data_dir)) if ref_docs else 0
    _write_fingerprint(data_dir, skills_fingerprint(roots))
    invalidate_fn("skills")
    invalidate_fn("skill_refs")
    return {"status": "rebuilt", "skills": n_skills, "refs": n_refs, "roots": len(roots)}


def _index(skill_docs: list[Document], ref_docs: list[Document]) -> int:
    """Embed + index the collected docs. Returns skill-chunk count. Torch-heavy
    (imported lazily so `collect_skill_documents` stays torch-free)."""
    if not skill_docs:
        print("No SKILL.md files found.")
        return 0

    from ziro.rag.indexer import index_raw_documents

    count = index_raw_documents(skill_docs, collection="skills")
    print(f"Indexed {count} skill chunks from {len(skill_docs)} SKILL.md files")

    if ref_docs:
        ref_count = index_raw_documents(ref_docs, collection="skill_refs")
        print(f"Indexed {ref_count} ref chunks from {len(ref_docs)} reference/script files")

    return count


def load_all_skills(skills_dir: str = "./skills") -> int:
    """Index every SKILL.md (+ references/scripts) under a single ``skills_dir``.
    Returns the skill-chunk count. (Single-root; see `load_all_skills_layered`.)"""
    skill_docs, ref_docs = collect_skill_documents([skills_dir])
    return _index(skill_docs, ref_docs)


def load_all_skills_layered() -> int:
    """Index skills across the bottom-to-top layer chain (F39): project → user →
    bundled, deduped by id (most-specific wins), writing the F40 fingerprint so a
    later auto-reload can skip an unchanged library. Force-rebuilds (a manual/CLI
    index is always authoritative). Returns the skill-chunk count."""
    res = reindex_skills(force=True)
    return int(res.get("skills", 0))


if __name__ == "__main__":
    load_all_skills_layered()
