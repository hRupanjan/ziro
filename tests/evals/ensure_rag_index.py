"""Index the goldens' source documents when this workspace has no docs index.

The single-turn goldens were written from a handful of ``docs/*.md`` files and
``README.md`` (each golden's ``source_file``) and expect the agent to answer with
``search_rag``. That tool is only offered when the workspace has a docs index
(``rag_has_documents()``), which lives in the workspace data dir (``.ziro/data``
in this repo). Without one, every such golden fails for an environment reason:
on 2026-10-02 20 of 39 did, because the only index was a stale
``./data/faiss_docs`` from before the project layer.

Only those source files are indexed, not all of ``docs/``: the design history in
``docs/superpowers/`` would crowd the retrieval with superseded detail.

Indexing is local (ONNX embeddings), no API spend. Run from the repo root:
``python tests/evals/ensure_rag_index.py`` (``eval-smoke.ps1`` does it for the
live tiers).
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DATASET = Path(__file__).with_name(".dataset.json")


def golden_sources(dataset: Path = DATASET) -> list[str]:
    """The repo files the goldens were written from, as paths that exist here."""
    data = json.loads(dataset.read_text(encoding="utf-8"))
    goldens = data if isinstance(data, list) else data.get("goldens", [])
    out: set[str] = set()
    for g in goldens:
        raw = str(g.get("source_file") or "").replace("\\", "/")
        if not raw:
            continue
        # Recorded as absolute paths on the machine that generated the dataset.
        for anchor in ("/docs/", "/README.md"):
            if anchor in raw:
                rel = raw[raw.rindex(anchor) + 1:]
                if (REPO / rel).is_file():
                    out.add(str(REPO / rel))
                break
    return sorted(out)


def ensure_index(sources: Sequence[str] | None = None) -> bool:
    """Build the docs index if missing. True when it built one."""
    from ziro.rag.retriever import rag_has_documents

    if rag_has_documents():
        return False
    from ziro.rag.indexer import index_documents

    index_documents(list(sources if sources is not None else golden_sources()))
    return True


if __name__ == "__main__":
    print("indexed the eval docs" if ensure_index() else "docs index present")
