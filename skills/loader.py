"""Index all SKILL.md files in the skills directory into the vector store.

Discovery is **layered, bottom-to-top** (F39): `load_all_skills_layered()` walks
every `skill_roots()` layer — `<proj>/.ziro/skills` → `~/.ziro/skills` → bundled
`skills/` — deduping by skill id so a project/user skill shadows a bundled one.
`collect_skill_documents(roots)` is the torch-free half (build the Document list);
the embedding/index call lives in `index_raw_documents` (imported lazily).
"""

import os
from pathlib import Path

from langchain_core.documents import Document

_REF_EXTENSIONS = {".md"}
_SCRIPT_EXTENSIONS = {".py", ".sh"}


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
    bundled, deduped by id (most-specific wins). This is what a runtime reload
    (F40) drives so project/user skills become searchable, not just bundled ones."""
    from ziro.core.paths import skill_roots

    skill_docs, ref_docs = collect_skill_documents(list(skill_roots()))
    return _index(skill_docs, ref_docs)


if __name__ == "__main__":
    load_all_skills_layered()
