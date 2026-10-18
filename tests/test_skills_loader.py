"""Tests for the layered skills keyword index (F39/F40).

``collect_skill_documents`` walks a list of skill roots (most-specific first) and
builds one LangChain ``Document`` per SKILL.md, deduping by skill id so a project/user
skill shadows a bundled one. ``skills_index`` / ``reindex_skills`` build the BM25
index over those documents, cached in memory by the library's fingerprint.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _fresh_index(monkeypatch):
    """Each test starts with fresh default and explicit-root libraries."""
    import ziro.skills.loader as loader
    import ziro.sources.skills as skills

    monkeypatch.setattr(skills, "_default_library", None)
    monkeypatch.setattr(loader, "_roots_key", None)
    monkeypatch.setattr(loader, "_roots_library", None)

def _make_skill(root: Path, skill_id: str, body: str) -> None:
    d = root / skill_id
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {skill_id}\ndescription: d\n---\n\n{body}\n", encoding="utf-8"
    )


def test_collect_merges_roots_and_dedupes_by_id(tmp_path: Path):
    from ziro.skills.loader import collect_skill_documents

    proj = tmp_path / "proj"
    bundled = tmp_path / "bundled"
    _make_skill(proj, "shared", "PROJECT VERSION")
    _make_skill(proj, "only-proj", "op")
    _make_skill(bundled, "shared", "BUNDLED VERSION")
    _make_skill(bundled, "only-bundled", "ob")

    skill_docs = collect_skill_documents([proj, bundled])
    names = sorted(d.metadata["skill_name"] for d in skill_docs)
    assert names == ["only-bundled", "only-proj", "shared"]  # union, deduped

    shared = next(d for d in skill_docs if d.metadata["skill_name"] == "shared")
    assert "PROJECT VERSION" in shared.page_content  # most-specific layer wins


def test_collect_does_not_read_references(tmp_path: Path, monkeypatch):
    """References are loaded on demand by load_skill_ref, never by the index build."""
    import builtins

    from ziro.skills.loader import collect_skill_documents

    root = tmp_path / "r"
    _make_skill(root, "s", "body")
    (root / "s" / "references").mkdir()
    (root / "s" / "references" / "guide.md").write_text("GUIDE", encoding="utf-8")
    (root / "s" / "scripts").mkdir()
    (root / "s" / "scripts" / "run.py").write_text("print()", encoding="utf-8")

    opened: list[str] = []
    real_open = builtins.open

    def _spy(f, *a, **k):
        opened.append(str(f))
        return real_open(f, *a, **k)

    monkeypatch.setattr(builtins, "open", _spy)
    docs = collect_skill_documents([root], verbose=False)
    assert [d.metadata["skill_name"] for d in docs] == ["s"]
    assert all(p.endswith("SKILL.md") for p in opened)


def test_collect_skips_missing_roots(tmp_path: Path):
    from ziro.skills.loader import collect_skill_documents

    real = tmp_path / "real"
    _make_skill(real, "a", "x")
    skill_docs = collect_skill_documents([tmp_path / "nope", real])
    assert [d.metadata["skill_name"] for d in skill_docs] == ["a"]


def test_explicit_root_library_creation_is_locked(tmp_path: Path, monkeypatch):
    import ziro.skills.loader as loader
    import ziro.sources as sources

    entered, release = Event(), Event()
    real_library = sources.SkillLibrary

    def slow_library(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return real_library(*args, **kwargs)

    monkeypatch.setattr(sources, "SkillLibrary", slow_library)
    roots: list[str | Path] = [tmp_path]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(loader._library, roots)
        assert entered.wait(2)
        second = pool.submit(loader._library, roots)
        release.set()
        assert first.result() is second.result()


# --- F40: staleness fingerprint --------------------------------------------

def test_fingerprint_stable_and_nonempty(tmp_path: Path):
    from ziro.skills.loader import skills_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "hello")
    f1 = skills_fingerprint([root])
    f2 = skills_fingerprint([root])
    assert isinstance(f1, str) and f1 and f1 == f2


def test_fingerprint_changes_when_a_skill_is_edited(tmp_path: Path):
    from ziro.skills.loader import skills_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "hello")
    f1 = skills_fingerprint([root])
    (root / "a" / "SKILL.md").write_text(
        "---\nname: a\ndescription: d\n---\n\nhello world much longer now\n",
        encoding="utf-8",
    )
    assert skills_fingerprint([root]) != f1


def test_fingerprint_changes_when_a_skill_is_added_or_removed(tmp_path: Path):
    from ziro.skills.loader import skills_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    f1 = skills_fingerprint([root])
    _make_skill(root, "b", "y")
    f2 = skills_fingerprint([root])
    assert f2 != f1


def test_fingerprint_ignores_shadowed_bundled_skill(tmp_path: Path):
    """Editing a bundled skill that a project skill shadows must NOT flip the
    fingerprint — it is not what gets indexed (Option A dedupe at collect time)."""
    from ziro.skills.loader import skills_fingerprint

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


def test_fingerprint_ignores_reference_edits(tmp_path: Path):
    """References are not indexed, so editing one must not force a rebuild."""
    from ziro.skills.loader import skills_fingerprint

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    (root / "a" / "references").mkdir()
    guide = root / "a" / "references" / "guide.md"
    guide.write_text("short", encoding="utf-8")
    f1 = skills_fingerprint([root])
    guide.write_text("a much longer reference body now", encoding="utf-8")
    assert skills_fingerprint([root]) == f1


# --- F40: fingerprint-cached keyword index ----------------------------------

def test_skills_index_finds_skill_by_keyword(tmp_path: Path):
    from ziro.skills.loader import skills_index

    root = tmp_path / "r"
    _make_skill(root, "pdf-report", "Build a PDF report with reportlab tables.")
    _make_skill(root, "docx", "Create Word documents.")
    hits = skills_index([root]).search("create a pdf report", k=3)
    assert hits and hits[0].metadata["skill_name"] == "pdf-report"


def test_skills_index_is_cached_until_the_library_changes(tmp_path: Path):
    from ziro.skills.loader import skills_index

    root = tmp_path / "r"
    _make_skill(root, "a", "alpha")
    first = skills_index([root])
    assert skills_index([root]) is first  # unchanged fingerprint: reused
    _make_skill(root, "b", "bravo")  # a skill added since the last search
    second = skills_index([root])
    assert second is not first
    assert [d.metadata["skill_name"] for d in second.search("bravo", k=1)] == ["b"]


def test_collect_is_silent_when_not_verbose(tmp_path: Path, capsys):
    """The search path runs on the TUI's graph thread, which must not print."""
    from ziro.skills.loader import collect_skill_documents

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    collect_skill_documents([root], verbose=False)
    assert capsys.readouterr().out == ""


def test_reindex_skips_when_fingerprint_matches(tmp_path: Path):
    from ziro.skills.loader import reindex_skills

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    assert reindex_skills(roots=[root])["status"] == "rebuilt"
    res = reindex_skills(roots=[root])
    assert res["status"] == "skipped"
    assert res["skills"] == 1 and res["roots"] == 1


def test_reindex_default_roots_use_combined_skill_roots(tmp_path: Path, monkeypatch):
    """F33.1: with roots=None, reindex pulls native + plugin roots via
    discovery.combined_skill_roots() (so /reload-skills surfaces plugin skills)."""
    from ziro.skills import loader
    from ziro.plugins import discovery

    sentinel = [tmp_path / "root_a", tmp_path / "root_b"]
    monkeypatch.setattr(discovery, "combined_skill_roots", lambda: sentinel)
    res = loader.reindex_skills(force=True)  # roots omitted -> combined
    assert res["roots"] == 2  # the two sentinel roots were used


def test_reindex_force_rebuilds_even_when_unchanged(tmp_path: Path):
    from ziro.skills.loader import reindex_skills, skills_index

    root = tmp_path / "r"
    _make_skill(root, "a", "x")
    first = skills_index([root])
    res = reindex_skills(force=True, roots=[root])
    assert res["status"] == "rebuilt"
    assert skills_index([root]) is not first  # force ignores the matching fingerprint
