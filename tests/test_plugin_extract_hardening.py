"""PR 5 review fix batch 2: duplicate members, the real byte count, the entry-count memory bound.

Offline: archives are built in memory and written under ``tmp_path``.
"""

import io
import os
import tarfile
import time
import warnings
import zipfile

import pytest

from tests.test_plugin_fetchers_archive import _tar, _zip


def _dup_zip(names: list[str]) -> bytes:
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for n in names:
                z.writestr(n, b"x")
    return buf.getvalue()


@pytest.mark.parametrize("names", [["x", "x"], ["x", "./x"], ["d/x", "d//x".replace("//", "/"), "d/x"]])
def test_safe_extract_refuses_duplicate_zip_members(tmp_path, names):
    from ziro.plugins.fetchers import FetchError, safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_dup_zip(names))
    t0 = time.monotonic()
    with pytest.raises(FetchError, match="duplicate"):
        safe_extract(a, tmp_path / "out")
    assert time.monotonic() - t0 < 2 and not (tmp_path / "out").exists()


def test_safe_extract_refuses_duplicate_tar_members(tmp_path):
    from ziro.plugins.fetchers import FetchError, safe_extract

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n in ("x", "x"):
            info = tarfile.TarInfo(n)
            info.size = 1
            t.addfile(info, io.BytesIO(b"1"))
    a = tmp_path / "a.tgz"
    a.write_bytes(buf.getvalue())
    with pytest.raises(FetchError, match="duplicate"):
        safe_extract(a, tmp_path / "out")


def test_safe_extract_counts_the_bytes_actually_written(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"a": b"1" * 600, "b": b"2" * 600}))
    # the declared sizes pass; the written bytes must not exceed the total cap
    monkeypatch.setattr(fetchers, "_check_member_caps", lambda members, size: None)
    monkeypatch.setattr(fetchers, "MAX_TOTAL_BYTES", 1000)
    with pytest.raises(fetchers.FetchError, match="too large"):
        fetchers.safe_extract(a, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_tar_entries_are_read_lazily(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    a = tmp_path / "a.tgz"
    a.write_bytes(_tar({f"f{i}": b"1" for i in range(50)}))
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 3)
    seen = {"n": 0}
    real_next = tarfile.TarFile.next

    def counting_next(self):
        seen["n"] += 1
        return real_next(self)

    monkeypatch.setattr(tarfile.TarFile, "next", counting_next)
    monkeypatch.setattr(tarfile.TarFile, "getmembers", lambda self: pytest.fail("getmembers reads every header"))
    with pytest.raises(fetchers.FetchError, match="entries"):
        fetchers.safe_extract(a, tmp_path / "out")
    assert seen["n"] <= 6


def test_zip_entry_count_is_checked_before_the_directory_is_parsed(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({f"f{i}": b"1" for i in range(10)}))
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 3)

    class Boom:
        def __init__(self, *a, **k):
            pytest.fail("ZipFile parsed the central directory")

    monkeypatch.setattr(fetchers.zipfile, "ZipFile", Boom)
    with pytest.raises(fetchers.FetchError, match="entries"):
        fetchers.safe_extract(a, tmp_path / "out")


def test_zip_directory_size_is_capped_before_parsing(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"a": b"1"}))
    monkeypatch.setattr(fetchers, "MAX_ZIP_DIRECTORY_BYTES", 10)
    with pytest.raises(fetchers.FetchError, match="entries"):
        fetchers.safe_extract(a, tmp_path / "out")


def test_zip64_entry_count_is_read_from_the_zip64_record(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(70_000):
            z.writestr(f"f{i}", b"")
    a = tmp_path / "big.zip"
    a.write_bytes(buf.getvalue())
    assert fetchers.zipfile.is_zipfile(a)
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 66_000)
    monkeypatch.setattr(fetchers.zipfile, "ZipFile", lambda *a, **k: pytest.fail("the directory was parsed"))
    with pytest.raises(fetchers.FetchError, match="entries"):
        fetchers.safe_extract(a, tmp_path / "out")


def test_strip_single_top_keeps_a_child_with_the_top_name(tmp_path):
    from ziro.plugins.fetchers import safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"x/x/plugin.json": b"{}", "x/readme": b"r"}))
    safe_extract(a, tmp_path / "out")
    assert (tmp_path / "out" / "x" / "plugin.json").read_bytes() == b"{}"
    assert (tmp_path / "out" / "readme").read_bytes() == b"r"
    b = tmp_path / "b.zip"
    b.write_bytes(_zip({"x/x": b"file"}))
    safe_extract(b, tmp_path / "out2")
    assert (tmp_path / "out2" / "x").read_bytes() == b"file"


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_extraction_keeps_the_exec_bit_and_nothing_else(tmp_path):
    from ziro.plugins.fetchers import safe_extract

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, mode in (("run.sh", 0o4777), ("plain.txt", 0o666), ("grp.sh", 0o2775)):
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o100000 | mode) << 16
            z.writestr(info, "x")
    a = tmp_path / "a.zip"
    a.write_bytes(buf.getvalue())
    safe_extract(a, tmp_path / "out", strip_top=False)
    mode = lambda n: (tmp_path / "out" / n).stat().st_mode & 0o7777  # noqa: E731
    assert mode("run.sh") == 0o755 and mode("grp.sh") == 0o755 and mode("plain.txt") == 0o644
    b = tmp_path / "b.tgz"
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w:gz") as t:
        info = tarfile.TarInfo("bin")
        info.size, info.mode = 1, 0o4777
        t.addfile(info, io.BytesIO(b"x"))
    b.write_bytes(tb.getvalue())
    safe_extract(b, tmp_path / "out3", strip_top=False)
    assert (tmp_path / "out3" / "bin").stat().st_mode & 0o7777 == 0o755
