"""make_rag_tools() tool bodies — search_rag, search_skills (unscoped / scoped /
plugin-filtered), and load_skill_ref (path-safety, scope gate, real file read).
Plus _load_vectorstore's cache and dev/no-index branches. The tools are called
through their raw ``.func`` so the InjectedToolArg config is passed directly."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

import ziro.rag.retriever as r


@dataclass
class _Doc:
    page_content: str
    metadata: dict = field(default_factory=dict)


class _FakeVS:
    def __init__(self, docs):
        self._docs = docs

    def similarity_search(self, query, k=4):
        return self._docs[:k]


class _FakeIndex:
    """Stands in for the skills BM25 index (``skills.loader.skills_index``)."""

    def __init__(self, docs):
        self._docs = docs

    def __len__(self):
        return len(self._docs)

    def search(self, query, k):
        return self._docs[:k]


def _skills(monkeypatch, docs):
    import skills.loader as loader

    monkeypatch.setattr(loader, "skills_index", lambda roots=None: _FakeIndex(docs))


def _tools():
    return {t.name: t for t in r.make_rag_tools()}


@pytest.fixture(autouse=True)
def _no_plugin_owners(monkeypatch):
    # Default: no plugin owns any skill → _filter_plugin_skills is a pass-through
    # and load_skill_ref's plugin gate never blocks.
    import ziro.plugins.discovery as disc

    monkeypatch.setattr(disc, "plugin_skill_owners", lambda: {})


# --------------------------------------------------------------------------- #
# search_rag
# --------------------------------------------------------------------------- #
def test_search_rag_no_index(monkeypatch):
    monkeypatch.setattr(r, "_load_vectorstore", lambda c: None)
    out = _tools()["search_rag"].func("q")
    assert "No documents indexed yet" in out


def test_search_rag_no_hits(monkeypatch):
    monkeypatch.setattr(r, "_load_vectorstore", lambda c: _FakeVS([]))
    out = _tools()["search_rag"].func("q")
    assert "No relevant documents found" in out


def test_search_rag_joins_hits(monkeypatch):
    vs = _FakeVS([_Doc("alpha"), _Doc("beta")])
    monkeypatch.setattr(r, "_load_vectorstore", lambda c: vs)
    out = _tools()["search_rag"].func("q")
    assert "alpha" in out and "beta" in out and "---" in out


# --------------------------------------------------------------------------- #
# search_skills
# --------------------------------------------------------------------------- #
def test_search_skills_empty_library(monkeypatch):
    _skills(monkeypatch, [])
    out = _tools()["search_skills"].func("q", config=None)
    assert "No skills found" in out


def test_search_skills_unscoped_returns_hits_with_refs(monkeypatch):
    _skills(monkeypatch, [_Doc("do the thing", {"skill_name": "alpha"})])
    monkeypatch.setattr(r, "_list_skill_refs", lambda name: ["guide.md"])
    out = _tools()["search_skills"].func("q", config=None)
    assert "do the thing" in out
    assert "Available references for 'alpha'" in out
    assert "guide.md" in out


def test_search_skills_no_hits(monkeypatch):
    class _NoHits(_FakeIndex):
        def search(self, query, k):
            return []

    import skills.loader as loader

    monkeypatch.setattr(loader, "skills_index", lambda roots=None: _NoHits([_Doc("x")]))
    out = _tools()["search_skills"].func("q", config=None)
    assert "No relevant skills found for this query" in out


def test_search_skills_scoped_filters_to_declared_skills(monkeypatch):
    _skills(monkeypatch, [
        _Doc("in-scope", {"skill_name": "alpha"}),
        _Doc("out-of-scope", {"skill_name": "beta"}),
    ])
    monkeypatch.setattr(r, "_list_skill_refs", lambda name: [])
    cfg = {"configurable": {"scoped_skills": ["alpha"]}}
    out = _tools()["search_skills"].func("q", config=cfg)
    assert "in-scope" in out
    assert "out-of-scope" not in out


def test_search_skills_scoped_no_match_reports_scope(monkeypatch):
    _skills(monkeypatch, [_Doc("nope", {"skill_name": "gamma"})])
    cfg = {"configurable": {"scoped_skills": ["alpha", "beta"]}}
    out = _tools()["search_skills"].func("q", config=cfg)
    assert "within your scoped skills" in out
    assert "alpha" in out and "beta" in out


# --------------------------------------------------------------------------- #
# load_skill_ref
# --------------------------------------------------------------------------- #
def test_load_skill_ref_rejects_traversal():
    out = _tools()["load_skill_ref"].func("../evil", "x.md", config=None)
    assert out == "Invalid skill_name or filename."


def test_load_skill_ref_scope_gate():
    cfg = {"configurable": {"scoped_skills": ["alpha"]}}
    out = _tools()["load_skill_ref"].func("beta", "x.md", config=cfg)
    assert "outside your scoped skills" in out


def test_load_skill_ref_reads_file(tmp_path, monkeypatch):
    skill_dir = tmp_path / "alpha" / "references"
    skill_dir.mkdir(parents=True)
    (skill_dir / "guide.md").write_text("hello ref", encoding="utf-8")
    monkeypatch.setattr(r, "_resolve_skill_root", lambda name: str(tmp_path))
    out = _tools()["load_skill_ref"].func("alpha", "guide.md", config=None)
    assert out == "hello ref"


def test_load_skill_ref_missing_file_lists_available(tmp_path, monkeypatch):
    skill_dir = tmp_path / "alpha" / "references"
    skill_dir.mkdir(parents=True)
    (skill_dir / "guide.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(r, "_resolve_skill_root", lambda name: str(tmp_path))
    out = _tools()["load_skill_ref"].func("alpha", "nope.md", config=None)
    assert "not found in skill 'alpha'" in out
    assert "guide.md" in out  # hint lists what IS available


def test_skill_refs_list_files_not_directories(tmp_path, monkeypatch):
    # docx ships scripts/office/ (a package); offering it made the agent call
    # load_skill_ref("docx", "office"), which can only fail.
    scripts = tmp_path / "alpha" / "scripts"
    (scripts / "office").mkdir(parents=True)
    (scripts / "pack.py").write_text("x", encoding="utf-8")
    monkeypatch.setattr(r, "_resolve_skill_root", lambda name: str(tmp_path))
    assert r._list_skill_refs("alpha") == ["pack.py"]


# --------------------------------------------------------------------------- #
# _load_vectorstore branches
# --------------------------------------------------------------------------- #
def test_load_vectorstore_returns_cached(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(r, "_CACHE", {"docs": sentinel})
    assert r._load_vectorstore("docs") is sentinel


def test_load_vectorstore_dev_no_index_returns_and_caches_none(tmp_path, monkeypatch):
    monkeypatch.setattr(r, "_CACHE", {})
    monkeypatch.setattr(r, "get_embeddings", lambda: object())
    monkeypatch.setattr(r.config, "use_production", lambda: False)
    monkeypatch.setattr(r, "resolve_workspace_data_dir", lambda: tmp_path)
    assert r._load_vectorstore("docs") is None
    assert r._CACHE["docs"] is None  # negative result cached
