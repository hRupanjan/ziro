"""ensure_rag_index builds the docs index only when the workspace has none."""
from __future__ import annotations

import pytest

import ensure_rag_index


def test_builds_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_index(src: list[str]) -> int:
        calls.append(src)
        return 1

    monkeypatch.setattr("ziro.rag.retriever.rag_has_documents", lambda: False)
    monkeypatch.setattr("ziro.rag.indexer.index_documents", fake_index)
    assert ensure_rag_index.ensure_index(["a.md"]) is True
    assert calls == [["a.md"]]


def test_skips_when_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ziro.rag.retriever.rag_has_documents", lambda: True)
    monkeypatch.setattr("ziro.rag.indexer.index_documents", lambda src: pytest.fail("indexed again"))
    assert ensure_rag_index.ensure_index() is False


def test_golden_sources_are_the_dataset_files() -> None:
    srcs = ensure_rag_index.golden_sources()
    names = {p.replace("\\", "/").rsplit("/", 1)[-1] for p in srcs}
    assert "README.md" in names and "subagents.md" in names
    assert not any("superpowers" in p for p in srcs)
    assert all(__import__("pathlib").Path(p).is_file() for p in srcs)
