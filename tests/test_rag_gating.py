"""search_rag is bound only when the 'docs' corpus is actually indexed — an empty
index otherwise wastes a turn ('No documents indexed yet') the persona reflexively
triggers. rag_has_documents() is the torch-free gate build_graph uses."""

from __future__ import annotations


def test_rag_has_documents_false_when_no_index(tmp_path, monkeypatch):
    import ziro.rag.retriever as r

    monkeypatch.setattr(r, "resolve_workspace_data_dir", lambda: tmp_path)
    monkeypatch.setattr(r.config, "use_production", lambda: False)
    assert r.rag_has_documents() is False


def test_rag_has_documents_true_when_index_dir_exists(tmp_path, monkeypatch):
    import ziro.rag.retriever as r

    monkeypatch.setattr(r, "resolve_workspace_data_dir", lambda: tmp_path)
    monkeypatch.setattr(r.config, "use_production", lambda: False)
    (tmp_path / "faiss_docs").mkdir()
    assert r.rag_has_documents() is True


def test_rag_has_documents_true_in_prod(monkeypatch):
    import ziro.rag.retriever as r

    monkeypatch.setattr(r.config, "use_production", lambda: True)
    assert r.rag_has_documents() is True


def test_invalidate_drops_cache_entry_idempotently():
    """F40: invalidate(collection) drops the module vectorstore cache so the next
    search reloads the freshly-rebuilt index; a missing key is a no-op."""
    import ziro.rag.retriever as r

    r._CACHE["skills"] = object()  # pretend an index is loaded + cached
    r.invalidate("skills")
    assert "skills" not in r._CACHE
    r.invalidate("skills")  # idempotent — no KeyError on an absent key


def test_rag_has_documents_is_torch_free():
    """The gate runs on the torch-free graph-build path — it must not import torch."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "from ziro.rag.retriever import rag_has_documents\n"
        "rag_has_documents()\n"
        "sys.exit(1 if 'torch' in sys.modules else 0)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"rag_has_documents pulled in torch.\n{proc.stderr[:800]}"
