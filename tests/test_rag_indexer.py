"""Document indexing — _load_sources (dir/file/unknown), and the dev/FAISS write
path for index_documents / index_raw_documents. FAISS.from_documents is faked so
no embeddings model or torch is loaded; the real RecursiveCharacterTextSplitter
runs over real Document objects."""

from __future__ import annotations

import pytest
from langchain_core.documents import Document

import ziro.rag.indexer as idx


class _FakeFAISS:
    saved_to: list[str] = []

    def __init__(self, splits):
        self.splits = splits

    @classmethod
    def from_documents(cls, splits, embeddings):
        return cls(splits)

    def save_local(self, path):
        type(self).saved_to.append(path)


@pytest.fixture(autouse=True)
def _dev_and_fake_faiss(monkeypatch, tmp_path):
    _FakeFAISS.saved_to = []
    monkeypatch.setattr(idx.config, "use_production", lambda: False)
    monkeypatch.setattr(idx, "get_embeddings", lambda: object())
    monkeypatch.setattr(idx, "resolve_workspace_data_dir", lambda: tmp_path)
    import langchain_community.vectorstores as vs_mod

    monkeypatch.setattr(vs_mod, "FAISS", _FakeFAISS)


# --------------------------------------------------------------------------- #
# _load_sources
# --------------------------------------------------------------------------- #
def test_load_sources_reads_txt_and_md_from_dir(tmp_path):
    (tmp_path / "a.txt").write_text("plain text", encoding="utf-8")
    (tmp_path / "b.md").write_text("# markdown", encoding="utf-8")
    docs = idx._load_sources([str(tmp_path)])
    contents = " ".join(d.page_content for d in docs)
    assert "plain text" in contents
    assert "markdown" in contents


def test_load_sources_reads_single_file(tmp_path):
    f = tmp_path / "note.txt"
    f.write_text("solo file", encoding="utf-8")
    docs = idx._load_sources([str(f)])
    assert any("solo file" in d.page_content for d in docs)


def test_load_sources_skips_unknown(capsys):
    docs = idx._load_sources(["/definitely/not/a/real/path.xyz"])
    assert docs == []
    assert "Skipping unknown source" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# index_documents
# --------------------------------------------------------------------------- #
def test_index_documents_no_docs_returns_zero(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert idx.index_documents([str(empty)]) == 0
    assert "No documents found" in capsys.readouterr().out


def test_index_documents_writes_faiss(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "doc.md").write_text("some indexable content", encoding="utf-8")
    n = idx.index_documents([str(src)], collection="docs")
    assert n >= 1
    assert any(p.endswith("faiss_docs") for p in _FakeFAISS.saved_to)


# --------------------------------------------------------------------------- #
# index_raw_documents
# --------------------------------------------------------------------------- #
def test_index_raw_documents_empty_returns_zero():
    assert idx.index_raw_documents([]) == 0


def test_index_raw_documents_writes_faiss():
    docs = [Document(page_content="skill body", metadata={"skill_name": "alpha"})]
    n = idx.index_raw_documents(docs, collection="skills")
    assert n >= 1
    assert any(p.endswith("faiss_skills") for p in _FakeFAISS.saved_to)
