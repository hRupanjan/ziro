"""SkillsSnapshot: the frozen skills context value (embeddable sources 4.3).

`build_skills_snapshot` renders the catalog (or the one-line search hint) a
context-channel provider hands to the model at turn start; `SkillsSnapshot.diff`
is the change text between two turns. Pure and byte-stable: no I/O here.
"""

from __future__ import annotations

import hashlib

from ziro.sources.snapshot import SkillsSnapshot, build_skills_snapshot


def meta(id, desc="d", origin="host", plugin=None):
    from ziro.sources.skills import SkillMeta

    return SkillMeta(id, id, desc, "src", origin, plugin, None)


def snap(metas, mode="auto", view=None, limits=(30, 6000), active_plugin_ids=None):
    return build_skills_snapshot(
        "v1", metas, view=view, mode=mode, limits=limits, active_plugin_ids=active_plugin_ids
    )


def _metas(n):
    return [meta(f"s{i:02d}") for i in range(n)]


metas2 = _metas(2)
metas30 = _metas(30)
metas31 = _metas(31)
a = [meta("a")]
ab = [meta("a"), meta("b")]
bc = [meta("b"), meta("c")]
PDF_MD = "---\nname: pdf\ndescription: Make PDFs\n---\nUse reportlab.\n"


def test_catalog_lines_sorted_and_cut():
    s = snap([meta("b", "short"), meta("a", "x" * 300)], mode="catalog")
    assert s.text == "- a: " + "x" * 200 + "\n- b: short"


def test_multiline_description_is_one_line():
    assert snap([meta("a", "line1\n\n  **line2**")], mode="catalog").text == "- a: line1 **line2**"


def test_search_mode_line():
    assert (
        snap(metas2, mode="search").text
        == "2 skills available; call search_skills before producing any artifact"
    )


def test_empty_library_says_no_skills_available():
    assert snap([], mode="auto").text == snap([], mode="search").text == "no skills available"


def test_auto_at_limits_is_catalog_and_above_is_search():
    assert snap(metas30, limits=(30, 6000)).mode == "catalog"
    assert snap(metas31, limits=(30, 6000)).mode == "search"
    assert snap(metas2, limits=(30, len(snap(metas2, mode="catalog").text) - 1)).mode == "search"


def test_snapshot_is_byte_stable():
    assert snap(metas2) == snap(metas2)


def test_plugin_toggle_changes_version_with_same_library():
    p = meta("cc:pdf", origin="plugin", plugin="market/x")
    on, off = snap([p], active_plugin_ids={"market/x"}), snap([p], active_plugin_ids=set())
    assert on.ids == {"cc:pdf"}
    assert off.ids == frozenset()
    assert on.version != off.version


def test_non_plugin_entries_ignore_toggles():
    assert snap([meta("h")], active_plugin_ids=set()).ids == {"h"}


def test_view_filters_ids():
    assert snap(ab, view={"a"}).ids == {"a"}


def test_mode_flip_changes_version():
    assert snap(metas2, mode="catalog").version != snap(metas2, mode="search").version


def test_diff_none_when_unchanged():
    assert snap(ab).diff(snap(ab)) is None


def test_diff_added_and_removed():
    assert snap(bc).diff(snap(ab)) == "skills added: c; removed: a"
    assert snap(a).diff(snap(ab)) == "skills removed: b"


def test_diff_full_text_on_mode_flip_and_first_turn():
    grown = snap(metas31, mode="auto")
    assert grown.diff(snap(metas30, mode="auto")) == grown.text
    assert grown.diff(None) == grown.text


def test_mode_of_text():
    assert (
        SkillsSnapshot.mode_of_text("3 skills available; call search_skills before producing any artifact")
        == "search"
    )
    assert SkillsSnapshot.mode_of_text("no skills available") == "catalog"


def test_context_snapshot_uses_library_version():
    from ziro.sources import MappingSource, SkillLibrary

    lib = SkillLibrary([MappingSource({"skills/pdf/SKILL.md": PDF_MD})])
    s = lib.context_snapshot(None, "catalog", (30, 6000), None)
    assert s.ids == {"pdf"}
    assert s.version == hashlib.sha1("\x00".join([lib.version(), "catalog", "pdf"]).encode()).hexdigest()
