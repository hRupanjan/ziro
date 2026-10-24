"""PR 5 review fix batch 2: raw (identity) downloads, the wall-clock deadline, the pin, SSRF blocks.

Offline: an ``httpx.MockTransport`` or a plain local socket on 127.0.0.1 (the
pin is pointed at it; no name is resolved).
"""

import gzip
import socket
import threading
import time

import httpx
import pytest

from tests.plugin_fx import plugin_env  # noqa: F401
from tests.test_plugin_fetchers_archive import _Chunks, _client, public_dns  # noqa: F401

_REAL_GAI = socket.getaddrinfo


def test_download_asks_for_identity_and_refuses_a_content_encoding(public_dns, monkeypatch):
    from ziro.plugins.fetchers import FetchError, download

    seen = []

    def handler(req):
        seen.append(req.headers.get("accept-encoding"))
        return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=_Chunks(gzip.compress(b"0" * 5_000_000)))

    _client(monkeypatch, handler)
    with pytest.raises(FetchError, match="encoding"):
        download("https://good.example/a", headers={"accept-encoding": "gzip"}, max_bytes=1024, timeout=5)
    assert seen == ["identity"]


def test_download_accepts_an_identity_encoding(public_dns, monkeypatch):
    from ziro.plugins.fetchers import download

    _client(monkeypatch, lambda req: httpx.Response(200, headers={"content-encoding": "identity"}, content=b"ok"))
    assert download("https://good.example/a", max_bytes=100, timeout=5) == b"ok"


def _drip_server():
    """A server that sends the start of a header block, then one byte every 0.2 s."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    stop = threading.Event()

    def serve():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            def drip(c=conn):
                try:
                    c.sendall(b"HTTP/1.1 200 OK\r\nX-A: ")
                    for _ in range(100):
                        if stop.is_set():
                            break
                        time.sleep(0.2)
                        c.sendall(b"a")
                except OSError:
                    pass
                finally:
                    c.close()
            threading.Thread(target=drip, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return srv, stop


@pytest.fixture
def drip(public_dns, monkeypatch):
    from ziro.plugins import fetchers

    srv, stop = _drip_server()
    port = srv.getsockname()[1]
    real_pin = fetchers._pin

    def pin(url, ip):
        p = real_pin(url, ip)
        return p._replace(url=f"http://127.0.0.1:{port}/x")

    fake_gai = fetchers.socket.getaddrinfo
    monkeypatch.setattr(
        fetchers.socket, "getaddrinfo", lambda host, *a, **k: (_REAL_GAI if host == "127.0.0.1" else fake_gai)(host, *a, **k)
    )
    monkeypatch.setattr(fetchers, "_pin", pin)
    monkeypatch.setattr(fetchers, "_HTTP_TRANSPORT", None)
    yield
    stop.set()
    srv.close()


def test_download_deadline_covers_the_header_phase(drip):
    from ziro.plugins.fetchers import FetchError, download

    t0 = time.monotonic()
    with pytest.raises(FetchError, match="timed out"):
        download("https://good.example/a", max_bytes=100, timeout=1)
    assert time.monotonic() - t0 < 2.5


def test_marketplace_json_deadline_covers_the_header_phase(drip, monkeypatch, tmp_path):
    from ziro.plugins import fetchers

    monkeypatch.setattr(fetchers, "MARKET_JSON_TIMEOUT_S", 1.0)
    t0 = time.monotonic()
    with pytest.raises(fetchers.FetchError, match="timed out"):
        fetchers.fetch_marketplace_json("https://good.example/m.json", tmp_path / "m")
    assert time.monotonic() - t0 < 2.5


def test_download_deadline_covers_the_dns_lookup(public_dns, monkeypatch):
    from ziro.plugins import fetchers

    release = threading.Event()

    def slow_gai(host, port, *a, **k):
        release.wait(10)
        raise socket.gaierror("late")

    monkeypatch.setattr(fetchers.socket, "getaddrinfo", slow_gai)
    t0 = time.monotonic()
    try:
        with pytest.raises(fetchers.FetchError, match="timed out"):
            fetchers.download("https://good.example/a", max_bytes=100, timeout=1)
        assert time.monotonic() - t0 < 2.5
    finally:
        release.set()


def test_marketplace_json_survives_deep_nesting(public_dns, monkeypatch, tmp_path):
    from ziro.plugins import fetchers

    body = b"[" * 200_000 + b"]" * 200_000
    _client(monkeypatch, lambda req: httpx.Response(200, content=body))
    with pytest.raises(fetchers.FetchError, match="not valid JSON"):
        fetchers.fetch_marketplace_json("https://good.example/m.json", tmp_path / "m")


def test_pin_presents_an_idna_host_and_brackets_ipv6():
    from ziro.plugins.fetchers import _pin

    p = _pin("https://bücher.example/a", "93.184.216.34")
    assert p.headers["Host"] == "xn--bcher-kva.example" and p.extensions["sni_hostname"] == "xn--bcher-kva.example"
    p = _pin("https://[2606:4700::1]:8443/a", "2606:4700::1")
    assert p.headers["Host"] == "[2606:4700::1]:8443"


def test_download_headers_follow_the_origin_not_just_the_host(public_dns, monkeypatch):
    from ziro.plugins.fetchers import download

    seen = []

    def handler(req):
        seen.append(req.headers.get("x-tok"))
        if req.url.path == "/a":
            return httpx.Response(302, headers={"location": "https://good.example:8443/b"})
        return httpx.Response(200, content=b"p")

    _client(monkeypatch, handler)
    assert download("https://good.example/a", headers={"X-Tok": "t"}, max_bytes=100, timeout=5) == b"p"
    assert seen == ["t", None]


@pytest.mark.parametrize("addr", ["192.0.0.192", "192.0.0.1", "192.88.99.1"])
def test_ssrf_refuses_the_protocol_assignment_blocks(addr):
    from ziro.webfetch.ssrf import classify_address

    assert classify_address(addr)
    assert classify_address(f"::ffff:{addr}")
