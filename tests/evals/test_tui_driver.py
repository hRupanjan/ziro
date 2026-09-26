import zipfile
from pathlib import Path

import tui_driver
from cascade import UNREADABLE

_BRIEF = Path(__file__).with_name("fixtures") / "eval_ws" / "brief.pdf"


def test_read_extracts_pdf_and_docx_text(tmp_path):
    assert "ORCHID-7741" in tui_driver._read(_BRIEF)
    doc = tmp_path / "m.docx"
    with zipfile.ZipFile(doc, "w") as z:
        z.writestr("word/document.xml",
                   "<w:body><w:p><w:r><w:t>Launch &amp; memo</w:t></w:r></w:p>"
                   "<w:p><w:r><w:t>BLUEHERON</w:t></w:r></w:p></w:body>")
    assert tui_driver._read(doc).split() == ["Launch", "&", "memo", "BLUEHERON"]


def test_read_marks_fake_documents_unreadable(tmp_path):
    for name in ("fake.pdf", "fake.docx"):
        f = tmp_path / name
        f.write_text("just text, wrong format", encoding="utf-8")
        assert tui_driver._read(f).startswith(UNREADABLE)


def test_snapshot_and_resolve_cover_workspace_and_scratch(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    temp = tmp_path / "temp"
    (ws / "eval_ws").mkdir(parents=True)
    (ws / ".ziro").mkdir()
    (ws / ".ziro" / "ckpt.db").write_text("x")
    monkeypatch.setattr(tui_driver, "_WS_ROOT", ws)
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    from ziro.core.paths import resolve_scratch_dir

    tid = "abc123"
    own = resolve_scratch_dir(tid, ws)
    sub = own.with_name(f"{tid}--researcher")
    other = own.with_name("otherthread")
    for d in (own, sub, other):
        d.mkdir(parents=True)
    before = tui_driver._snapshot(tid)
    (ws / "eval_ws" / "out.pdf").write_text("x")
    (own / "draft.py").write_text("x")
    (sub / "notes.md").write_text("y")
    (other / "leak.txt").write_text("z")
    assert tui_driver._snapshot(tid) - before == {
        "eval_ws/out.pdf", "tmp://draft.py", "tmp://notes.md"
    }
    assert tui_driver._resolve("tmp://notes.md", tid) == sub / "notes.md"
    assert tui_driver._resolve("tmp://nope", tid) is None
    assert tui_driver._resolve("eval_ws/out.pdf", tid) == ws / "eval_ws" / "out.pdf"
