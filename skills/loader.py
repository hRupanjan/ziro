"""Index all SKILL.md files in the skills directory into the vector store."""

import os

from langchain_core.documents import Document

_REF_EXTENSIONS = {".md"}
_SCRIPT_EXTENSIONS = {".py", ".sh"}


def load_all_skills(skills_dir: str = "./skills") -> int:
    """Walk skills_dir, find SKILL.md files and reference/script files, index them. Returns chunk count."""
    skill_docs: list[Document] = []
    ref_docs: list[Document] = []

    for root, dirs, files in os.walk(skills_dir):
        dirs[:] = [d for d in dirs if not d.startswith((".", "__"))]
        for filename in files:
            if filename != "SKILL.md":
                continue
            path = os.path.join(root, filename)
            skill_name = os.path.basename(root)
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
                subdir_path = os.path.join(root, subdir)
                if not os.path.isdir(subdir_path):
                    continue
                for ref_file in os.listdir(subdir_path):
                    ext = os.path.splitext(ref_file)[1].lower()
                    if ext not in extensions:
                        continue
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


if __name__ == "__main__":
    load_all_skills()
