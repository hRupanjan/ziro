"""Tests for the layered skills indexer collection (F39).

``collect_skill_documents`` is the torch-free half of the indexer: it walks a list
of skill roots (most-specific first) and builds the LangChain ``Document`` list,
deduping by skill id so a project/user skill shadows a bundled one — without ever
touching the vector store. The actual embedding/index call stays in
``load_all_skills`` / ``load_all_skills_layered`` (torch, not unit-tested here).
"""

from __future__ import annotations

from pathlib import Path



def _record(calls: list[str], coll: str, n: int) -> int:
    """index_fn stub: note the collection indexed, report ``n`` docs."""
    calls.append(coll)
    return n

def _make_skill(root: Path, skill_id: str, body: str) -> None:
    d = root / skill_id
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {skill_id}\ndescription: d\n---\n\n{body}\n", encoding="utf-8"
    )


def test_collect_merges_roots_and_dedupes_by_id(tmp_path: Path):
    from skills.loader import collect_skill_documents

    proj = tmp_path / "proj"
    bundled = tmp_path / "bundled"
    _make_skill(proj, "shared", "PROJECT VERSION")
    _make_skill(proj, "only-proj", "op")
    _make_skill(bundled, "shared", "BUNDLED VERSION")
    _make_skill(bundled, "only-bundled", "ob")

    skill_docs, _ref_docs = collect_skill_documents([proj, bundled])
    names = sorted(d.metadata["skill_name"] for d in skill_docs)
    assert names == ["only-bundled", "only-proj", "shared"]  # union, deduped

    shared = next(d for d in skill_docs if d.metadata["skill_name"] == "shared")
    assert "PROJECT VERSION" in shared.page_content  # most-specific layer wins


def test_collect_dedupes_references_by_skill_and_filename(tmp_path: Path):
    from skills.loader import collect_skill_documents

    proj = tmp_path / "proj"
    bundled = tmp_path / "bundled"
    _make_skill(proj, "s", "proj body")
    (proj / "s" / "references").mkdir()
    (proj / "s" / "references" / "guide.md").write_text("PROJ GUIDE", encoding="utf-8")
    _make_skill(bundled, "s", "bundled body")
    (bundled / "s" / "references").mkdir()
    (bundled / "s" / "references" / "guide.md").write_text("BUNDLED GUIDE", encoding="utf-8")

    _skill_docs, ref_docs = collect_skill_documents([proj, bundled])
    guides = [d for d in ref_docs if d.metadata["filename"] == "guide.md"]
    assert len(guides) == 1  # one skill 's' → one guide.md, project wins
    assert "PROJ GUIDE" in guides[0].page_content


def test_collect_skips_missing_roots(tmp_path: Path):
    from skills.loader import collect_skill_documents

    real = tmp_path / "real"
    _make_skill(real, "a", "x")
    skill_docs, _ = collect_skill_documents([tmp_path / "nope", real])
    assert [d.metadata["skill_name"] for d in skill_docs] == ["a"]


# --- F40: staleness fingerprint --------------------------------------------

def test_fingerprint_stable_and_nonempty(tmp_path: Path):
    from skills.loader import skills_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "hello")
    f1 = skills_fingerprint([root])
    f2 = skills_fingerprint([root])
    assert isinstance(f1, str) and f1 and f1 == f2


def test_fingerprint_changes_when_a_skill_is_edited(tmp_path: Path):
    from skills.loader import skills_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "hello")
    f1 = skills_fingerprint([root])
    (root / "a" / "SKILL.md").write_text(
        "---\nname: a\ndescription: d\n---\n\nhello world much longer now\n",
        encoding="utf-8",
    )
    assert skills_fingerprint([root]) != f1


def test_fingerprint_changes_when_a_skill_is_added_or_removed(tmp_path: Path):
    from skills.loader import skills_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    f1 = skills_fingerprint([root])
    _make_skill(root, "b", "y")
    f2 = skills_fingerprint([root])
    assert f2 != f1


def test_fingerprint_ignores_shadowed_bundled_skill(tmp_path: Path):
    """Editing a bundled skill that a project skill shadows must NOT flip the
    fingerprint — it is not what gets indexed (Option A dedupe at collect time)."""
    from skills.loader import skills_fingerprint

    proj = tmp_path / "proj"
    bundled = tmp_path / "bundled"
    _make_skill(proj, "shared", "proj wins")
    _make_skill(bundled, "shared", "bundled loses")
    f1 = skills_fingerprint([proj, bundled])
    (bundled / "shared" / "SKILL.md").write_text(
        "---\nname: shared\ndescription: d\n---\n\nbundled edited, still shadowed\n",
        encoding="utf-8",
    )
    assert skills_fingerprint([proj, bundled]) == f1


# --- F40: needs_reindex gate ------------------------------------------------

def test_needs_reindex_true_without_index_or_fingerprint(tmp_path: Path):
    from skills.loader import needs_reindex

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    data = tmp_path / "data"
    data.mkdir()
    assert needs_reindex([root], data) is True


def test_needs_reindex_false_when_fingerprint_matches(tmp_path: Path):
    from skills.loader import needs_reindex, skills_fingerprint, _write_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    data = tmp_path / "data"
    (data / "faiss_skills").mkdir(parents=True)  # index present
    _write_fingerprint(data, skills_fingerprint([root]))
    assert needs_reindex([root], data) is False


def test_needs_reindex_true_when_content_changed(tmp_path: Path):
    from skills.loader import needs_reindex, skills_fingerprint, _write_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    data = tmp_path / "data"
    (data / "faiss_skills").mkdir(parents=True)
    _write_fingerprint(data, skills_fingerprint([root]))
    _make_skill(root, "b", "y")  # library changed
    assert needs_reindex([root], data) is True


# --- F40: reindex orchestrator (indexer injected to stay torch-free) --------

def test_reindex_skips_when_fingerprint_matches(tmp_path: Path):
    from skills.loader import reindex_skills, skills_fingerprint, _write_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    data = tmp_path / "data"
    (data / "faiss_skills").mkdir(parents=True)
    _write_fingerprint(data, skills_fingerprint([root]))

    calls: list[str] = []
    res = reindex_skills(
        data_dir=data, roots=[root],
        index_fn=lambda docs, coll, dd: _record(calls, coll, len(docs)),
        invalidate_fn=lambda c: None,
    )
    assert res["status"] == "skipped"
    assert calls == []  # no embedding happened on the skip path


def test_reindex_rebuilds_writes_fingerprint_and_invalidates(tmp_path: Path):
    from skills.loader import reindex_skills, _read_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    data = tmp_path / "data"
    data.mkdir()
    calls: list[tuple[str, int]] = []
    inval: list[str] = []

    def fake_index(docs, coll, dd):
        (Path(dd) / f"faiss_{coll}").mkdir(parents=True, exist_ok=True)  # simulate write
        calls.append((coll, len(docs)))
        return len(docs)

    res = reindex_skills(
        data_dir=data, roots=[root], index_fn=fake_index,
        invalidate_fn=lambda c: inval.append(c),
    )
    assert res["status"] == "rebuilt"
    assert res["skills"] >= 1 and res["roots"] == 1
    assert any(c[0] == "skills" for c in calls)
    assert "skills" in inval  # cache dropped so the next search reloads
    assert _read_fingerprint(data)  # fingerprint persisted


def test_reindex_default_roots_use_combined_skill_roots(tmp_path: Path, monkeypatch):
    """F33.1: with roots=None, reindex pulls native + plugin roots via
    discovery.combined_skill_roots() (so /reload-skills surfaces plugin skills)."""
    from skills import loader
    from ziro.plugins import discovery

    sentinel = [tmp_path / "root_a", tmp_path / "root_b"]
    monkeypatch.setattr(discovery, "combined_skill_roots", lambda: sentinel)
    res = loader.reindex_skills(
        force=True, data_dir=tmp_path / "data",  # roots omitted → combined
        index_fn=lambda docs, coll, dd: 0, invalidate_fn=lambda c: None,
    )
    assert res["roots"] == 2  # the two sentinel roots were used


def test_reindex_force_rebuilds_even_when_unchanged(tmp_path: Path):
    from skills.loader import reindex_skills, skills_fingerprint, _write_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    data = tmp_path / "data"
    (data / "faiss_skills").mkdir(parents=True)
    _write_fingerprint(data, skills_fingerprint([root]))

    calls: list[str] = []
    res = reindex_skills(
        force=True, data_dir=data, roots=[root],
        index_fn=lambda docs, coll, dd: _record(calls, coll, len(docs)),
        invalidate_fn=lambda c: None,
    )
    assert res["status"] == "rebuilt"
    assert "skills" in calls  # force ignores the matching fingerprint
