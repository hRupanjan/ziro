"""make_rag_tools() tool bodies — search_rag, search_skills (unscoped / scoped /
plugin-filtered), and load_skill_ref (path-safety, scope gate, real file read).
Plus _load_vectorstore's cache and dev/no-index branches. The tools are called
through their raw ``.func`` so the InjectedToolArg config is passed directly."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

import ziro.rag.retriever as r
from ziro.sources import DirectorySource, MappingSource, SkillLibrary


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
    """Stands in for the skills BM25 index (``ziro.skills.loader.skills_index``)."""

    def __init__(self, docs):
        self._docs = docs

    def __len__(self):
        return len(self._docs)

    def search(self, query, k):
        return self._docs[:k]


def _map_lib(files):
    return SkillLibrary([MappingSource(files)])


def _dir_lib(root):
    for folder in root.iterdir():
        if folder.is_dir() and not (folder / "SKILL.md").exists():
            (folder / "SKILL.md").write_text("q", encoding="utf-8")
    from ziro.core.resources import skill_ref_extensions

    return SkillLibrary([DirectorySource(root, layout="skills")], ref_extensions=skill_ref_extensions)


def _set_default(monkeypatch, lib):
    monkeypatch.setattr("ziro.sources.skills.default_skill_library", lambda: lib)


def _skills(monkeypatch, docs):
    files = {f"skills/{doc.metadata.get('skill_name', 'x')}/SKILL.md": f"{doc.page_content} q" for doc in docs}
    lib = _map_lib(files)
    _set_default(monkeypatch, lib)
    return lib


def _text_func(tool):
    """``tool.func`` returning just the text: the skill tools also return a success artifact (D35 seam)."""
    f = tool.func
    return SimpleNamespace(func=lambda *a, **k: (out[0] if isinstance(out := f(*a, **k), tuple) else out))


def _tools():
    return {t.name: _text_func(t) for t in r.make_rag_tools()}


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
    out = _tools()["search_skills"].func("q", state={}, config=None)
    assert "No skills found" in out


def test_search_skills_unscoped_returns_hits_with_refs(monkeypatch):
    _skills(monkeypatch, [_Doc("do the thing", {"skill_name": "alpha"})])
    monkeypatch.setattr(r, "_list_skill_refs", lambda lib, name: ["guide.md"])
    out = _tools()["search_skills"].func("q", state={}, config=None)
    assert "do the thing" in out
    assert "Available references for 'alpha'" in out
    assert "guide.md" in out


def test_search_skills_no_hits(monkeypatch):
    lib = _map_lib({"skills/x/SKILL.md": "no hit q"})
    monkeypatch.setattr(lib, "search", lambda query, k, refresh=True: [])
    _set_default(monkeypatch, lib)
    out = _tools()["search_skills"].func("q", state={}, config=None)
    assert "No relevant skills found for this query" in out


def test_search_skills_scoped_filters_to_declared_skills(monkeypatch):
    lib = _skills(monkeypatch, [
        _Doc("in-scope", {"skill_name": "alpha"}),
        _Doc("out-of-scope", {"skill_name": "beta"}),
    ])
    monkeypatch.setattr(r, "_list_skill_refs", lambda library, name: [])
    cfg = {"configurable": {"skill_library": lib.scoped(["alpha"]), "scoped_skills": ["alpha"]}}
    out = _tools()["search_skills"].func("q", state={}, config=cfg)
    assert "in-scope" in out
    assert "out-of-scope" not in out


def test_search_skills_scoped_no_match_reports_scope(monkeypatch):
    lib = _skills(monkeypatch, [_Doc("nope", {"skill_name": "gamma"})])
    cfg = {"configurable": {"skill_library": lib.scoped(["alpha", "beta"]), "scoped_skills": ["alpha", "beta"]}}
    out = _tools()["search_skills"].func("q", state={}, config=cfg)
    assert "within your scoped skills" in out
    assert "alpha" in out and "beta" in out


# --------------------------------------------------------------------------- #
# load_skill_ref
# --------------------------------------------------------------------------- #
def test_load_skill_ref_rejects_traversal():
    out = _tools()["load_skill_ref"].func("../evil", "x.md", state={}, config=None)
    assert out == "Invalid skill_name or filename."


def test_load_skill_ref_scope_gate():
    lib = _map_lib({"skills/alpha/SKILL.md": "q"})
    cfg = {"configurable": {"skill_library": lib.scoped(["alpha"]), "scoped_skills": ["alpha"]}}
    out = _tools()["load_skill_ref"].func("beta", "x.md", state={}, config=cfg)
    assert "outside your scoped skills" in out


def test_load_skill_ref_reads_file(tmp_path, monkeypatch):
    skill_dir = tmp_path / "alpha" / "references"
    skill_dir.mkdir(parents=True)
    (skill_dir / "guide.md").write_text("hello ref", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path))
    out = _tools()["load_skill_ref"].func("alpha", "guide.md", state={}, config=None)
    assert out == "hello ref"


def test_load_skill_ref_missing_file_lists_available(tmp_path, monkeypatch):
    skill_dir = tmp_path / "alpha" / "references"
    skill_dir.mkdir(parents=True)
    (skill_dir / "guide.md").write_text("x", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path))
    out = _tools()["load_skill_ref"].func("alpha", "nope.md", state={}, config=None)
    assert "not found in skill 'alpha'" in out
    assert "guide.md" in out  # hint lists what IS available


def test_skill_refs_list_files_not_directories(tmp_path, monkeypatch):
    # docx ships scripts/office/ (a package); offering it made the agent call
    # load_skill_ref("docx", "office"), which can only fail.
    scripts = tmp_path / "alpha" / "scripts"
    (scripts / "office").mkdir(parents=True)
    (scripts / "pack.py").write_text("x", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path))
    assert r._list_skill_refs(_dir_lib(tmp_path), "alpha") == ["pack.py"]


def test_skill_refs_include_files_next_to_skill_md(tmp_path, monkeypatch):
    # pptx's SKILL.md links editing.md by bare name; it sits beside SKILL.md.
    skill = tmp_path / "alpha"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text("see editing.md", encoding="utf-8")
    (skill / "editing.md").write_text("sibling body", encoding="utf-8")
    (skill / "references" / "guide.md").write_text("ref body", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path))
    assert r._list_skill_refs(_dir_lib(tmp_path), "alpha") == ["editing.md", "guide.md"]  # no SKILL.md
    out = _tools()["load_skill_ref"].func("alpha", "editing.md", state={}, config=None)
    assert out == "sibling body"


def test_skill_refs_same_name_lists_once_and_sibling_wins(tmp_path, monkeypatch):
    skill = tmp_path / "alpha"
    (skill / "references").mkdir(parents=True)
    (skill / "guide.md").write_text("sibling", encoding="utf-8")
    (skill / "references" / "guide.md").write_text("nested", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path))
    assert r._list_skill_refs(_dir_lib(tmp_path), "alpha") == ["guide.md"]
    assert _tools()["load_skill_ref"].func("alpha", "guide.md", state={}, config=None) == "sibling"


def _nested_skill(tmp_path, monkeypatch):
    skill = tmp_path / "alpha"
    (skill / "reference").mkdir(parents=True)
    (skill / "scripts" / "office").mkdir(parents=True)
    (skill / "scripts" / "__pycache__").mkdir()
    (skill / ".git").mkdir()
    (skill / "SKILL.md").write_text("x", encoding="utf-8")
    (skill / "reference" / "components.md").write_text("components body", encoding="utf-8")
    (skill / "scripts" / "pack.py").write_text("pack body", encoding="utf-8")
    (skill / "scripts" / "office" / "unpack.py").write_text("unpack body", encoding="utf-8")
    (skill / "scripts" / "__pycache__" / "cached.py").write_text("x", encoding="utf-8")
    (skill / ".git" / "notes.md").write_text("x", encoding="utf-8")
    (tmp_path / "secret.md").write_text("outside the skill", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path))


def test_skill_refs_list_nested_files_by_path(tmp_path, monkeypatch):
    # mintlify links reference/components.md; docx links scripts/office/unpack.py.
    _nested_skill(tmp_path, monkeypatch)
    assert r._list_skill_refs(_dir_lib(tmp_path), "alpha") == [
        "pack.py", "reference/components.md", "scripts/office/unpack.py",
    ]  # __pycache__ and hidden dirs are never offered


def test_skill_refs_any_folder_in_the_skill(tmp_path, monkeypatch):
    # The Agent Skills spec allows any folder; assets/ and examples/ are common.
    skill = tmp_path / "alpha"
    for sub in ("assets", "examples"):
        (skill / sub).mkdir(parents=True)
    (skill / "SKILL.md").write_text("x", encoding="utf-8")
    (skill / "assets" / "template.yaml").write_text("k: v", encoding="utf-8")
    (skill / "examples" / "stdio-server.json").write_text("{}", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path))
    assert r._list_skill_refs(_dir_lib(tmp_path), "alpha") == ["assets/template.yaml", "examples/stdio-server.json"]
    load = _tools()["load_skill_ref"].func
    assert load("alpha", "assets/template.yaml", state={}, config=None) == "k: v"
    assert load("alpha", "examples/stdio-server.json", state={}, config=None) == "{}"


def test_load_skill_ref_reads_nested_path(tmp_path, monkeypatch):
    _nested_skill(tmp_path, monkeypatch)
    load = _tools()["load_skill_ref"].func
    assert load("alpha", "reference/components.md", state={}, config=None) == "components body"
    assert load("alpha", "scripts/office/unpack.py", state={}, config=None) == "unpack body"
    # Backslashes (Windows-style paths) and a path under scripts/ both resolve.
    assert load("alpha", "scripts\\office\\unpack.py", state={}, config=None) == "unpack body"
    assert load("alpha", "office/unpack.py", state={}, config=None) == "unpack body"


@pytest.mark.parametrize("bad", [
    "../secret.md",
    "reference/../../secret.md",
    "/etc/passwd.md",
    "C:/secret.md",
    ".git/notes.md",
    "scripts/__pycache__/cached.py",
    "reference//components.md",
])
def test_load_skill_ref_rejects_unsafe_paths(tmp_path, monkeypatch, bad):
    _nested_skill(tmp_path, monkeypatch)
    assert _tools()["load_skill_ref"].func("alpha", bad, state={}, config=None) == (
        "Invalid skill_name or filename."
    )


def test_search_skills_caps_listed_refs(tmp_path, monkeypatch):
    _skills(monkeypatch, [_Doc("body", {"skill_name": "alpha"})])
    names = [f"f{i:03}.md" for i in range(r._MAX_LISTED_REFS + 5)]
    monkeypatch.setattr(r, "_list_skill_refs", lambda library, name: names)
    out = _tools()["search_skills"].func("q", state={}, config=None)
    assert names[r._MAX_LISTED_REFS - 1] in out
    assert names[r._MAX_LISTED_REFS] not in out
    assert "(+5 more)" in out


def _ref_exts(monkeypatch, tmp_path, exts=None):
    """Point the settings layers at tmp_path, with ``skills.ref_extensions`` set
    when ``exts`` is given (else the shipped default applies)."""
    import yaml

    layer = tmp_path / "layer"
    layer.mkdir()
    if exts is not None:
        (layer / "settings.yaml").write_text(
            yaml.safe_dump({"skills": {"ref_extensions": exts}}), encoding="utf-8"
        )
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [layer])


def _skill_with_refs(tmp_path, monkeypatch):
    refs = tmp_path / "skills" / "alpha" / "references"
    refs.mkdir(parents=True)
    for name in ("guide.md", "data.json", "schema.XSD", "notes"):
        (refs / name).write_text(f"body of {name}", encoding="utf-8")
    scripts = tmp_path / "skills" / "alpha" / "scripts"
    scripts.mkdir()
    for name in ("run.ps1", "helper.js", "server.cjs", "install.mjs", "frame.html", "cache.pyc"):
        (scripts / name).write_text(f"body of {name}", encoding="utf-8")
    _set_default(monkeypatch, _dir_lib(tmp_path / "skills"))


def test_skill_refs_default_extensions(tmp_path, monkeypatch):
    # The default covers every text type the shipped skills keep in references/
    # and scripts/, extensionless bash helpers included; data/binary types stay out.
    _ref_exts(monkeypatch, tmp_path)
    _skill_with_refs(tmp_path, monkeypatch)
    assert r._list_skill_refs(_dir_lib(tmp_path / "skills"), "alpha") == [
        "data.json", "frame.html", "guide.md", "helper.js", "install.mjs", "notes", "run.ps1",
        "server.cjs",
    ]
    assert _tools()["load_skill_ref"].func("alpha", "notes", state={}, config=None) == "body of notes"
    assert _tools()["load_skill_ref"].func("alpha", "run.ps1", state={}, config=None) == "body of run.ps1"
    out = _tools()["load_skill_ref"].func("alpha", "schema.XSD", state={}, config=None)
    assert "not allowed" in out and "skills.ref_extensions" in out
    assert "(no extension)" in out


def test_skill_refs_empty_entry_allows_extensionless(tmp_path, monkeypatch):
    _ref_exts(monkeypatch, tmp_path, ["md", ""])
    _skill_with_refs(tmp_path, monkeypatch)
    assert r._list_skill_refs(_dir_lib(tmp_path / "skills"), "alpha") == ["guide.md", "notes"]


def test_skill_refs_extensions_from_settings(tmp_path, monkeypatch):
    # Bare and upper-case entries normalise to ".ext"; matching ignores case.
    _ref_exts(monkeypatch, tmp_path, ["md", ".JSON", "xsd"])
    _skill_with_refs(tmp_path, monkeypatch)
    assert r._list_skill_refs(_dir_lib(tmp_path / "skills"), "alpha") == ["data.json", "guide.md", "schema.XSD"]
    out = _tools()["load_skill_ref"].func("alpha", "data.json", state={}, config=None)
    assert out == "body of data.json"


def _project_and_user_layers(monkeypatch, tmp_path, *, trusted):
    """A project layer widening ref_extensions over a user layer's default."""
    import yaml

    proj, user = tmp_path / "proj", tmp_path / "user"
    for layer, exts in ((proj, ["md", "json"]), (user, ["md"])):
        layer.mkdir()
        (layer / "settings.yaml").write_text(
            yaml.safe_dump({"skills": {"ref_extensions": exts}}), encoding="utf-8"
        )
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [proj, user])
    monkeypatch.setattr(
        "ziro.core.agent_profiles._untrusted_project_ziro",
        lambda: None if trusted else proj,
    )


def test_skill_refs_untrusted_project_cannot_widen(tmp_path, monkeypatch):
    _project_and_user_layers(monkeypatch, tmp_path, trusted=False)
    _skill_with_refs(tmp_path, monkeypatch)
    assert r._list_skill_refs(_dir_lib(tmp_path / "skills"), "alpha") == ["guide.md"]  # user layer's list wins
    out = _tools()["load_skill_ref"].func("alpha", "data.json", state={}, config=None)
    assert "not allowed" in out


def test_skill_refs_trusted_project_can_widen(tmp_path, monkeypatch):
    _project_and_user_layers(monkeypatch, tmp_path, trusted=True)
    _skill_with_refs(tmp_path, monkeypatch)
    assert r._list_skill_refs(_dir_lib(tmp_path / "skills"), "alpha") == ["data.json", "guide.md"]


def test_skill_refs_empty_setting_allows_nothing(tmp_path, monkeypatch):
    _ref_exts(monkeypatch, tmp_path, [])
    _skill_with_refs(tmp_path, monkeypatch)
    assert r._list_skill_refs(_dir_lib(tmp_path / "skills"), "alpha") == []
    out = _tools()["load_skill_ref"].func("alpha", "guide.md", state={}, config=None)
    assert "not allowed" in out and "none" in out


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
