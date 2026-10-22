import sys
from pathlib import Path

import pytest

from ziro.lsp.uris import path_key, path_to_uri, uri_key, uri_to_path


def test_roundtrip_with_space(tmp_path):
    p = tmp_path / "a dir" / "m.py"
    uri = path_to_uri(p)
    assert uri.startswith("file:///") and "%20" in uri
    back = uri_to_path(uri)
    assert back is not None and path_key(back) == path_key(p)


def test_non_file_scheme_is_none():
    assert uri_to_path("untitled:Untitled-1") is None
    assert uri_key("https://example.com/x.py") is None


@pytest.mark.skipif(sys.platform != "win32", reason="drive letters are Windows-only")
def test_windows_encoded_lowercase_drive_matches():
    assert uri_key("file:///d%3A/Lab/x.py") == path_key(Path("D:/Lab/x.py"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX path form")
def test_posix_percent_decoding():
    assert uri_to_path("file:///tmp/a%20b.py") == Path("/tmp/a b.py")


def test_lsprotocol_is_a_hard_dependency():
    from lsprotocol import types

    assert types.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS == "textDocument/publishDiagnostics"


# Hostile input: an LSP server is a plugin-controlled process.


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX path form")
def test_percent_decoded_exactly_once():
    assert uri_to_path("file:///tmp/a%2520b.py") == Path("/tmp/a%20b.py")


@pytest.mark.parametrize("uri", [
    "file:///ws/../etc/passwd",
    "file:///ws/%2e%2e/etc/passwd",
    "file:///ws/%2E%2E%2Fetc",
    "file:relative/x.py",
    "file://remote-host/share/x.py",
    "file://user@evil/x.py",
    "file:///tmp/a%00b.py",
    "FILE-not:///x",
    "javascript:alert(1)",
    "file://[/x",
    "file://[::1/x",
    "",
    "file:///" + "a" * 40000,
])
def test_hostile_uris_are_none_and_never_raise(uri):
    if sys.platform == "win32" and uri.startswith("file://remote-host"):
        pytest.skip("a UNC path is a valid Windows form")
    assert uri_to_path(uri) is None
    assert uri_key(uri) is None


def test_localhost_is_local():
    if sys.platform != "win32":
        assert uri_to_path("file://localhost/tmp/x.py") == Path("/tmp/x.py")


def test_root_confines_to_the_workspace(tmp_path):
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (tmp_path / "ws-evil").mkdir()
    (tmp_path / "outside").mkdir()
    inside = path_to_uri(ws / "src" / "m.py")
    assert uri_to_path(inside, root=ws) == ws / "src" / "m.py"
    assert uri_to_path(path_to_uri(ws), root=ws) == ws
    assert uri_to_path(path_to_uri(tmp_path / "outside" / "x.py"), root=ws) is None
    assert uri_to_path(path_to_uri(tmp_path / "ws-evil" / "x.py"), root=ws) is None
    assert uri_key(path_to_uri(tmp_path / "outside" / "x.py"), root=ws) is None


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_root_refuses_a_symlink_that_escapes(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "outside").mkdir()
    (ws / "link").symlink_to(tmp_path / "outside")
    assert uri_to_path(path_to_uri(ws / "link" / "x.py"), root=ws) is None


def test_windows_forms_are_converted_on_any_platform():
    from ziro.lsp.uris import _local_path_text

    win = lambda u: _local_path_text(u, windows=True)  # noqa: E731
    assert win("file:///d%3A/Lab/x.py") == "d:\\Lab\\x.py"
    assert win("file:///D:/Lab/a%20b.py") == "D:\\Lab\\a b.py"
    assert win("file://server/share/x.py") == "\\\\server\\share\\x.py"
    assert win("file:///d%3A/a%5C..%5Cb") is None  # an encoded backslash is a separator
    assert win("file:///d%3A/../b") is None
    assert win("file:///x.py") is None  # no drive: not absolute on Windows
