"""PR 5 Task 4: guarded https downloads, archive sources, safe extraction (D60).

Fully offline: the resolver is a fake ``socket.getaddrinfo`` table and the
transport is an ``httpx.MockTransport``. No socket is opened, no name is
resolved and no request leaves the process.
"""

import hashlib
import io
import json
import socket
import tarfile
import zipfile

import httpx
import pytest

from tests.plugin_fx import plugin_env  # noqa: F401


def _zip(entries: dict[str, bytes], *, symlink: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in entries.items():
            z.writestr(n, b)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            z.writestr(info, "/etc/passwd")
    return buf.getvalue()


def _tar(entries: dict[str, bytes], *, kind: str | None = None, name: str = "link") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n, b in entries.items():
            info = tarfile.TarInfo(n)
            info.size = len(b)
            t.addfile(info, io.BytesIO(b))
        if kind == "symlink":
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            t.addfile(info)
        elif kind == "hardlink":
            info = tarfile.TarInfo(name)
            info.type = tarfile.LNKTYPE
            info.linkname = "a"
            t.addfile(info)
        elif kind == "device":
            info = tarfile.TarInfo(name)
            info.type = tarfile.CHRTYPE
            info.devmajor = 1
            info.devminor = 3
            t.addfile(info)
    return buf.getvalue()


@pytest.fixture
def public_dns(monkeypatch):
    from ziro.plugins import fetchers

    table = {
        "good.example": "93.184.216.34",
        "other.example": "93.184.216.35",
        "loop.example": "127.0.0.1",
        "meta.example": "169.254.169.254",
        "corp.example": "10.0.0.5",
        "v6meta.example": "fd00:ec2::254",
        "mapped.example": "::ffff:127.0.0.1",
        "cgnat.example": "100.64.0.1",
    }

    def fake_gai(host, port, *a, **k):
        addr = table[host]
        fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (addr, port or 443))]

    monkeypatch.setattr(fetchers.socket, "getaddrinfo", fake_gai)


class _Chunks(httpx.SyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data

    def __iter__(self):
        yield self.data


def _client(monkeypatch, handler):
    """Serve ``handler`` over a mock transport as a real stream (``download`` reads the raw bytes)."""
    from ziro.plugins import fetchers

    def streamed(req):
        r = handler(req)
        if not r.is_stream_consumed:
            return r
        return httpx.Response(r.status_code, headers=r.headers, stream=_Chunks(r.content))

    monkeypatch.setattr(fetchers, "_HTTP_TRANSPORT", httpx.MockTransport(streamed))


# --- the url vet ---------------------------------------------------------------


@pytest.mark.parametrize(
    "url,ok",
    [
        ("https://good.example/a.zip", True),
        ("https://other.example/a.zip", True),
        ("http://good.example/a.zip", False),
        ("https://loop.example/a.zip", False),
        ("https://meta.example/a.zip", False),
        ("https://v6meta.example/a.zip", False),
        ("https://mapped.example/a.zip", False),
        ("https://cgnat.example/a.zip", False),
        ("https://corp.example/a.zip", False),
        ("https://metadata.google.internal/x", False),
        ("https://metadata/x", False),
        ("ftp://good.example/a.zip", False),
        ("file:///etc/passwd", False),
        ("https:///a.zip", False),
    ],
)
def test_vet_download_url(public_dns, url, ok):
    from ziro.plugins.fetchers import vet_download_url

    reason, _ = vet_download_url(url)
    assert (reason is None) is ok, reason


def test_vet_download_url_reports_the_reason(public_dns):
    from ziro.plugins.fetchers import vet_download_url

    reason, ip = vet_download_url("https://loop.example/a.zip")
    assert reason is not None and "address" in reason and "127.0.0.1" in reason
    assert ip is None
    reason, ip = vet_download_url("http://good.example/a.zip")
    assert reason == "only https downloads are allowed" and ip is None


def test_vet_download_url_returns_the_vetted_address(public_dns):
    from ziro.plugins.fetchers import vet_download_url

    reason, ip = vet_download_url("https://good.example/a.zip")
    assert reason is None and ip == "93.184.216.34"


def test_vet_download_url_never_raises(public_dns, monkeypatch):
    from ziro.plugins import fetchers

    def boom(*a, **k):
        raise socket.gaierror("nope")

    monkeypatch.setattr(fetchers.socket, "getaddrinfo", boom)
    reason, ip = fetchers.vet_download_url("https://good.example/a.zip")
    assert reason is not None and ip is None


# --- the download ---------------------------------------------------------------


def test_download_follows_https_redirects_and_sends_headers(public_dns, monkeypatch):
    from ziro.plugins.fetchers import download

    seen = []

    def handler(req):
        seen.append((req.headers.get("host"), req.headers.get("x-tok")))
        if req.url.path == "/a":
            return httpx.Response(302, headers={"location": "https://good.example/b"})
        return httpx.Response(200, content=b"payload")

    _client(monkeypatch, handler)
    assert download("https://good.example/a", headers={"X-Tok": "t"}, max_bytes=100, timeout=5) == b"payload"
    assert seen == [("good.example", "t"), ("good.example", "t")]


def test_download_connects_to_the_vetted_address(public_dns, monkeypatch):
    """The pin: the request goes to the checked IP while the name is presented."""
    from ziro.plugins.fetchers import download

    seen = []

    def handler(req):
        seen.append((req.url.host, req.headers.get("host")))
        return httpx.Response(200, content=b"x")

    _client(monkeypatch, handler)
    download("https://good.example/a", max_bytes=100, timeout=5)
    assert seen == [("93.184.216.34", "good.example")]


def test_download_sends_entry_headers_only_to_the_entry_host(public_dns, monkeypatch):
    """A redirect to another host must not carry the entry's headers."""
    from ziro.plugins.fetchers import download

    seen = []

    def handler(req):
        seen.append((req.headers.get("host"), req.headers.get("x-tok")))
        if req.url.path == "/a":
            return httpx.Response(302, headers={"location": "https://other.example/b"})
        return httpx.Response(200, content=b"payload")

    _client(monkeypatch, handler)
    assert download("https://good.example/a", headers={"X-Tok": "t"}, max_bytes=100, timeout=5) == b"payload"
    assert seen == [("good.example", "t"), ("other.example", None)]


@pytest.mark.parametrize("location,match", [("http://good.example/b", "https"), ("https://loop.example/b", "address")])
def test_download_refuses_bad_redirect(public_dns, monkeypatch, location, match):
    from ziro.plugins.fetchers import FetchError, download

    _client(monkeypatch, lambda req: httpx.Response(302, headers={"location": location}))
    with pytest.raises(FetchError, match=match):
        download("https://good.example/a", max_bytes=100, timeout=5)


def test_download_redirect_limit_and_size_cap(public_dns, monkeypatch):
    from ziro.plugins.fetchers import FetchError, download

    n = {"i": 0}

    def loop(req):
        n["i"] += 1
        return httpx.Response(302, headers={"location": f"https://good.example/{n['i']}"})

    _client(monkeypatch, loop)
    with pytest.raises(FetchError, match="too many redirects"):
        download("https://good.example/0", max_bytes=100, timeout=5)
    assert n["i"] == 6
    _client(monkeypatch, lambda req: httpx.Response(200, content=b"x" * 101))
    with pytest.raises(FetchError, match="too large"):
        download("https://good.example/big", max_bytes=100, timeout=5)


def test_download_refuses_a_refused_host(public_dns, monkeypatch):
    from ziro.plugins.fetchers import FetchError, download

    _client(monkeypatch, lambda req: httpx.Response(200, content=b"x"))
    with pytest.raises(FetchError, match="address"):
        download("https://loop.example/a", max_bytes=100, timeout=5)


def test_download_refuses_a_non_2xx(public_dns, monkeypatch):
    from ziro.plugins.fetchers import FetchError, download

    _client(monkeypatch, lambda req: httpx.Response(404))
    with pytest.raises(FetchError, match="HTTP 404"):
        download("https://good.example/a", max_bytes=100, timeout=5)


def test_download_honours_the_timeout(public_dns, monkeypatch):
    from ziro.plugins.fetchers import FetchError, download

    _client(monkeypatch, lambda req: httpx.Response(200, content=b"x"))
    with pytest.raises(FetchError, match="timed out"):
        download("https://good.example/a", max_bytes=100, timeout=0)


def test_download_never_leaks_a_token(public_dns, monkeypatch):
    """A token in the url or in a header must never reach a message."""
    from ziro.plugins.fetchers import FetchError, download

    _client(monkeypatch, lambda req: httpx.Response(404))
    with pytest.raises(FetchError) as exc:
        download(
            "https://good.example/a?token=s3cret",
            headers={"Authorization": "Bearer s3cret"},
            max_bytes=100,
            timeout=5,
        )
    assert "s3cret" not in str(exc.value)


def test_download_turns_a_transport_error_into_a_fetch_error(public_dns, monkeypatch):
    from ziro.plugins import fetchers

    def handler(req):
        raise httpx.ConnectError("nope")

    _client(monkeypatch, handler)
    with pytest.raises(fetchers.FetchError, match="download failed"):
        fetchers.download("https://good.example/a", max_bytes=100, timeout=5)


# --- the extraction -------------------------------------------------------------


def test_safe_extract_strips_single_top_dir(tmp_path):
    from ziro.plugins.fetchers import safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"repo-abc/.claude-plugin/plugin.json": b"{}", "repo-abc/README.md": b"r"}))
    safe_extract(a, tmp_path / "out")
    assert (tmp_path / "out" / ".claude-plugin" / "plugin.json").is_file()
    safe_extract(a, tmp_path / "kept", strip_top=False)
    assert (tmp_path / "kept" / "repo-abc" / ".claude-plugin" / "plugin.json").is_file()


def test_safe_extract_keeps_two_top_entries(tmp_path):
    from ziro.plugins.fetchers import safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"one/a.txt": b"a", "two/b.txt": b"b"}))
    safe_extract(a, tmp_path / "out")
    assert (tmp_path / "out" / "one" / "a.txt").is_file()
    assert (tmp_path / "out" / "two" / "b.txt").is_file()


@pytest.mark.parametrize(
    "entries,symlink",
    [({"../evil": b"x"}, None), ({"/abs": b"x"}, None), ({"ok.txt": b"x"}, "link")],
)
def test_safe_extract_refuses_escapes_and_links(tmp_path, entries, symlink):
    from ziro.plugins.fetchers import FetchError, safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_zip(entries, symlink=symlink))
    with pytest.raises(FetchError):
        safe_extract(a, tmp_path / "out")
    assert not (tmp_path / "evil").exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "device"])
def test_safe_extract_refuses_links_and_devices_in_a_tar(tmp_path, kind):
    from ziro.plugins.fetchers import FetchError, safe_extract

    a = tmp_path / "a.tar.gz"
    a.write_bytes(_tar({"a.txt": b"x"}, kind=kind))
    with pytest.raises(FetchError, match="link|device"):
        safe_extract(a, tmp_path / "out")
    assert not (tmp_path / "out" / "link").exists()


@pytest.mark.parametrize("name", ["../evil", "/abs", "a/../../evil"])
def test_safe_extract_refuses_escaping_tar_names(tmp_path, name):
    from ziro.plugins.fetchers import FetchError, safe_extract

    a = tmp_path / "a.tar.gz"
    a.write_bytes(_tar({name: b"x"}))
    with pytest.raises(FetchError, match="escapes"):
        safe_extract(a, tmp_path / "out")
    assert not (tmp_path / "evil").exists()


def test_safe_extract_caps(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"a": b"1", "b": b"2", "c": b"3"}))
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 2)
    with pytest.raises(fetchers.FetchError, match="entries"):
        fetchers.safe_extract(a, tmp_path / "o1")
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 100)
    bomb = tmp_path / "b.zip"
    bomb.write_bytes(_zip({"z": b"0" * 200_000}))
    with pytest.raises(fetchers.FetchError, match="ratio"):
        fetchers.safe_extract(bomb, tmp_path / "o2")


def test_safe_extract_caps_the_file_and_total_size(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"a": b"1" * 1000}))
    monkeypatch.setattr(fetchers, "MAX_FILE_BYTES", 10)
    with pytest.raises(fetchers.FetchError, match="too large"):
        fetchers.safe_extract(a, tmp_path / "o1")
    monkeypatch.setattr(fetchers, "MAX_FILE_BYTES", 10_000)
    monkeypatch.setattr(fetchers, "MAX_TOTAL_BYTES", 10)
    with pytest.raises(fetchers.FetchError, match="too large"):
        fetchers.safe_extract(a, tmp_path / "o2")


def test_safe_extract_leaves_no_partial_tree(tmp_path):
    from ziro.plugins.fetchers import FetchError, safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"ok.txt": b"x", "../evil": b"y"}))
    with pytest.raises(FetchError):
        safe_extract(a, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_safe_extract_writes_a_sanitized_name(tmp_path):
    """A member stored as ``./x`` is written as ``x`` (and is found in the zip)."""
    from ziro.plugins.fetchers import safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({"./x.txt": b"x", "dir/": b""}))
    safe_extract(a, tmp_path / "out")
    assert (tmp_path / "out" / "x.txt").read_bytes() == b"x"
    assert (tmp_path / "out" / "dir").is_dir()


def test_safe_extract_refuses_a_dot_member(tmp_path):
    from ziro.plugins.fetchers import FetchError, safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(_zip({".": b"x"}))
    with pytest.raises(FetchError, match="escapes"):
        safe_extract(a, tmp_path / "out")


def test_safe_extract_reads_a_tar(tmp_path):
    from ziro.plugins.fetchers import safe_extract

    a = tmp_path / "a.tar.gz"
    a.write_bytes(_tar({"repo-1/.claude-plugin/plugin.json": b"{}", "repo-1/README.md": b"r"}))
    safe_extract(a, tmp_path / "out")
    assert (tmp_path / "out" / ".claude-plugin" / "plugin.json").is_file()
    safe_extract(a, tmp_path / "kept", strip_top=False)
    assert (tmp_path / "kept" / "repo-1" / "README.md").read_bytes() == b"r"


def test_safe_extract_refuses_a_corrupt_archive(tmp_path):
    from ziro.plugins.fetchers import FetchError, safe_extract

    a = tmp_path / "a.zip"
    a.write_bytes(b"not an archive at all")
    with pytest.raises(FetchError, match="could not read the archive"):
        safe_extract(a, tmp_path / "out")
    assert not (tmp_path / "out").exists()


# --- the archive source ---------------------------------------------------------


def test_archive_source_sha256_pin(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    data = _zip({"p/.claude-plugin/plugin.json": b'{"name": "p"}'})
    calls = []
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: (calls.append(kw), data)[1])
    good = hashlib.sha256(data).hexdigest()
    spec = fetchers.SourceSpec("archive", url="https://good.example/p.zip", sha256=good, headers=(("X-Tok", "t"),))
    assert fetchers.fetch(spec, tmp_path / "ok") == good
    assert calls[0]["headers"] == {"X-Tok": "t"} and calls[0]["max_bytes"] == fetchers.ARCHIVE_MAX_BYTES
    assert calls[0]["timeout"] == fetchers.ARCHIVE_TIMEOUT_S
    assert (tmp_path / "ok" / ".claude-plugin" / "plugin.json").is_file()
    with pytest.raises(fetchers.FetchError, match="sha256 mismatch"):
        fetchers.fetch(fetchers.SourceSpec("archive", url="https://good.example/p.zip", sha256="0" * 64), tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_archive_source_refuses_a_malformed_sha256_pin(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    data = _zip({"p/.claude-plugin/plugin.json": b"{}"})
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: data)
    with pytest.raises(fetchers.FetchError, match="sha256"):
        fetchers.fetch(
            fetchers.SourceSpec("archive", url="https://good.example/p.zip", sha256="not-a-hash"),
            tmp_path / "bad",
        )
    assert not (tmp_path / "bad").exists()


def test_archive_source_extracts_into_a_fresh_tree(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    data = _zip({"repo-1/.claude-plugin/plugin.json": b"{}"})
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: data)
    dest = tmp_path / "d"
    fetchers.fetch(fetchers.SourceSpec("archive", url="https://good.example/p.zip"), dest)
    assert (dest / ".claude-plugin" / "plugin.json").is_file()
    assert not (dest / "repo-1").exists()


def test_archive_source_leaves_no_tree_when_the_download_fails(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    def boom(url, **kw):
        raise fetchers.FetchError("download failed: HTTP 500")

    monkeypatch.setattr(fetchers, "download", boom)
    with pytest.raises(fetchers.FetchError, match="HTTP 500"):
        fetchers.fetch(fetchers.SourceSpec("archive", url="https://good.example/p.zip"), tmp_path / "d")
    assert not (tmp_path / "d").exists()


# --- the url marketplace --------------------------------------------------------


def test_url_marketplace_json_caps(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    seen = {}
    monkeypatch.setattr(
        fetchers, "download", lambda url, **kw: (seen.update(kw), b'{"name": "m", "plugins": []}')[1]
    )
    fetchers.fetch_marketplace_json("https://good.example/marketplace.json", tmp_path / "m")
    assert (tmp_path / "m" / ".claude-plugin" / "marketplace.json").is_file()
    assert (seen["max_bytes"], seen["timeout"]) == (5 * 1024 * 1024, 10.0)


def test_url_marketplace_json_needs_a_json_object(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    monkeypatch.setattr(fetchers, "download", lambda url, **kw: b"[1, 2]")
    with pytest.raises(fetchers.FetchError, match="not a JSON object"):
        fetchers.fetch_marketplace_json("https://good.example/marketplace.json", tmp_path / "m")
    assert not (tmp_path / "m" / ".claude-plugin" / "marketplace.json").exists()


def test_url_marketplace_json_needs_valid_json(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    monkeypatch.setattr(fetchers, "download", lambda url, **kw: b"not json")
    with pytest.raises(fetchers.FetchError, match="not valid JSON"):
        fetchers.fetch_marketplace_json("https://good.example/marketplace.json", tmp_path / "m")


def test_url_marketplace_json_is_bounded(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    seen = {}
    monkeypatch.setattr(
        fetchers,
        "download",
        lambda url, **kw: (seen.update(kw), json.dumps({"name": "m"}).encode("utf-8"))[1],
    )
    fetchers.fetch_marketplace_json("https://good.example/marketplace.json", tmp_path / "m")
    assert seen["max_bytes"] == fetchers.MARKET_JSON_MAX_BYTES == 5 * 1024 * 1024
    assert seen["timeout"] == fetchers.MARKET_JSON_TIMEOUT_S == 10.0
