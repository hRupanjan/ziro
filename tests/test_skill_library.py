import pytest
from loguru import logger

from ziro.sources import DEFAULT_REF_EXTENSIONS, MappingSource, SkillLibrary, UnsafePathError


def _src(skills: dict[str, str], sid: str = "m", extra: dict[str, str] | None = None) -> MappingSource:
    return MappingSource({**{f"skills/{k}/SKILL.md": v for k, v in skills.items()}, **(extra or {})}, id=sid)


def test_catalog_first_source_wins_and_search():
    a = _src({"pdf": "---\nname: PDF A\ndescription: from a\n---\nreportlab pdf body", "zip": "z"}, "a")
    lib = SkillLibrary([a, _src({"pdf": "---\nname: PDF B\n---\nb", "csv": "c"}, "b")])
    assert [m.skill_id for m in lib.catalog()] == ["csv", "pdf", "zip"]
    m = lib.meta("pdf")
    assert (m.name, m.description, m.source_id, m.origin, m.path) == ("PDF A", "from a", "a", "host", None)
    hit = lib.search("reportlab", k=3)[0]
    assert hit.skill_id == "pdf" and hit.score > 0 and "reportlab" in hit.text
    assert lib.index().search("reportlab", k=1)[0].metadata["skill_name"] == "pdf"


def test_two_libraries_are_isolated():
    lib_a, lib_b = SkillLibrary([_src({"alpha": "alpha body"})]), SkillLibrary([_src({"beta": "beta body"})])
    assert [m.skill_id for m in lib_b.catalog()] == ["beta"] and lib_b.search("alpha", k=3) == []
    idx_b = lib_b.index()
    assert lib_a.refresh(force=True) is True and lib_b.index() is idx_b


def test_scoped_view_and_tokens():
    lib = SkillLibrary([_src({"alpha": "alpha", "beta": "beta", "gamma": "gamma"})])
    s = lib.scoped(["alpha", "gamma"])
    assert [m.skill_id for m in s.catalog()] == ["alpha", "gamma"] and s.search("beta", k=3) == []
    assert s.scope == frozenset({"alpha", "gamma"}) and lib.scope is None
    assert lib.scoped(["gamma", "alpha"]) is s and s.token != lib.token and s.version() == lib.version()
    with pytest.raises(KeyError):
        s.read("beta", "SKILL.md")
    tokens = [SkillLibrary([]).token for _ in range(3)]
    assert tokens == sorted(set(tokens))


def test_read_safety_and_truncation():
    lib = SkillLibrary([_src({"big": "x"}, extra={"skills/big/references/huge.md": "a" * 300_000,
                                                    "skills/big/.git/x.md": "x", "skills/big/scripts/__pycache__/c.py": "c"})])
    out = lib.read("big", "references/huge.md")
    marker = "\n[truncated at 262144 bytes]"
    assert out.endswith(marker) and len(out.encode()) <= 262_144 + len(marker)
    assert lib.ref_files("big") == ["references/huge.md"]
    with pytest.raises(UnsafePathError):
        lib.read("big", "../x")
    with pytest.raises(KeyError):
        lib.read("nope", "SKILL.md")


def test_max_entries_refresh_and_stats():
    capped = SkillLibrary([_src({"a": "x", "b": "x", "c": "x"})], max_entries=2)
    assert [m.skill_id for m in capped.catalog()] == ["a", "b"]
    assert any("max_entries" in d.message for d in capped.diagnostics())
    lib = SkillLibrary([_src({"a": "alpha"}, "1"), _src({"b": "beta"}, "2")])
    assert lib.refresh() is True and lib.refresh() is False and lib.refresh(force=True) is True
    st = lib.stats()
    assert set(st) == {"skills", "chunks", "roots"} and (st["skills"], st["roots"]) == (2, 2)


class _Flaky:
    def __init__(self, inner: MappingSource, broken: bool = False) -> None:
        self.inner, self.id, self.broken = inner, inner.id, broken

    def files(self, prefix: str) -> list[str]:
        if self.broken:
            raise RuntimeError("down")
        return self.inner.files(prefix)

    def read(self, path: str) -> str:
        return self.inner.read(path)

    def version(self) -> str:
        if self.broken:
            raise RuntimeError("down")
        return self.inner.version()


def test_last_good_snapshot():
    flaky = _Flaky(_src({"a": "x"}))
    lib = SkillLibrary([flaky])
    assert [m.skill_id for m in lib.catalog()] == ["a"]
    flaky.broken = True
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    try:
        assert [m.skill_id for m in lib.catalog()] == ["a"]
    finally:
        logger.remove(sink)
    assert warnings
    diagnostics_before = len(lib.diagnostics())
    for _ in range(4):
        lib.diagnostics()
    assert len(lib.diagnostics()) == diagnostics_before
    cold = SkillLibrary([_Flaky(_src({"a": "x"}), broken=True)])
    assert cold.catalog() == [] and cold.diagnostics()


def test_empty_library_first_refresh_reports_build():
    lib = SkillLibrary([])
    assert lib.refresh() is True
    assert lib.refresh() is False


def test_ref_extensions_isolated_from_ambient_settings(tmp_path, monkeypatch):
    from ziro.core.resources import skill_ref_extensions

    (tmp_path / "settings.yaml").write_text("skills:\n  ref_extensions: [md]\n", encoding="utf-8")
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [tmp_path])
    assert SkillLibrary([]).ref_extensions() == DEFAULT_REF_EXTENSIONS and ".json" in DEFAULT_REF_EXTENSIONS
    assert SkillLibrary([], ref_extensions=skill_ref_extensions).ref_extensions() == frozenset({".md"})
