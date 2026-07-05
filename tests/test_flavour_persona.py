"""Flavour shared persona — Phase A: folder restructure + discovery + persona field.

See docs/superpowers/plans/2026-07-05-flavour-persona.md and
docs/superpowers/specs/2026-07-05-flavour-persona-design.md.
"""
from __future__ import annotations


def test_manifest_has_empty_persona_by_default(tmp_path):
    from app.core.flavours import load_flavour

    d = tmp_path / "x"
    d.mkdir()
    (d / "flavour.yaml").write_text(
        "name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n",
        encoding="utf-8",
    )
    m = load_flavour(d / "flavour.yaml")
    assert m.persona == ""


def test_manifest_loads_sibling_persona_md(tmp_path):
    from app.core.flavours import load_flavour

    d = tmp_path / "x"
    d.mkdir()
    (d / "flavour.yaml").write_text(
        "name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n",
        encoding="utf-8",
    )
    (d / "persona.md").write_text("You are a terse robot.\n", encoding="utf-8")
    m = load_flavour(d / "flavour.yaml")
    assert m.persona == "You are a terse robot."


def test_bundled_flavours_resolve_from_folders(monkeypatch, tmp_path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    from app.core.agent_profiles import all_flavours

    assert {f.name for f in all_flavours()} >= {"chat", "research", "safe"}


def test_persona_with_invalid_utf8_bytes_degrades(tmp_path):
    """A hand-edited persona.md saved in a non-UTF-8 codepage (common on
    Windows) must NOT raise — the module's contract is "parsing degrades,
    never raises". read_text(encoding='utf-8') raises UnicodeDecodeError
    (a ValueError subclass, not OSError) on such bytes."""
    from app.core.flavours import load_flavour

    d = tmp_path / "x"
    d.mkdir()
    (d / "flavour.yaml").write_text(
        "name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n",
        encoding="utf-8",
    )
    (d / "persona.md").write_bytes(b"\xff\xfe bad")
    m = load_flavour(d / "flavour.yaml")  # must not raise
    assert isinstance(m.persona, str)
    assert m.persona == ""
    # the manifest's other fields still loaded from flavour.yaml
    assert m.name == "x"
    assert m.default_agent == "default"
