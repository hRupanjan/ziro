"""Integration review, commit 2: processes, locks, network and environment."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import httpx
import pytest

from tests.plugin_fx import bare_repo, commit_all, consent_ledger, git, plugin_env, plugin_tree  # noqa: F401
from tests.test_plugin_fetchers_archive import _client, public_dns  # noqa: F401
from tests.test_plugin_node_deps import _npm_plugin, _trusted, pm  # noqa: F401
from tests.test_plugin_semver_deps import deps  # noqa: F401
from ziro.core import proctree


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie is gone for our purposes
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:  # no /proc, or the process was reaped between the two reads
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True


def _wait_gone(pid: int, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _sleeper() -> subprocess.Popen[bytes]:
    # no `sleep` binary on Windows; its own process group is the Windows form of start_new_session
    if os.name == "nt":
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(47)"], creationflags=0x00000200)
    return subprocess.Popen(["sleep", "47"], start_new_session=True)


# --- one registry of own-session children --------------------------------------------------------------

def test_cancel_session_kills_every_tracked_tree_and_refuses_new_children():
    a = _sleeper()
    assert proctree.track(a)
    proctree.cancel_session()
    a.wait(timeout=5)
    assert proctree.cancelled()
    b = _sleeper()
    assert proctree.track(b) is False                                  # started after the end: killed at once
    b.wait(timeout=5)


def test_kill_all_by_thread_name_spares_other_threads_children():
    mine, other = _sleeper(), _sleeper()
    proctree.track(mine)
    t = threading.Thread(target=lambda: proctree.track(other), name="someone-else")
    t.start()
    t.join()
    proctree.kill_all("someone-else")
    other.wait(timeout=5)
    assert mine.poll() is None
    proctree.kill_all()
    mine.wait(timeout=5)


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_a_hangup_kills_the_plugin_children_of_a_session(tmp_path):
    """SIGHUP used to kill only the language servers: an npm/git/hook child in its own session lived on."""
    pidfile = tmp_path / "child.pid"
    script = textwrap.dedent(f"""
        import os, signal, sys, threading, time
        from pathlib import Path
        from ziro.lsp.process import install_process_hooks
        from ziro.plugins import fetchers
        # a launcher (nohup, some CI wrappers) may leave SIGHUP ignored; a real hangup is not, and an ignored one
        # would let the sleeper run out its 47 s and the test pass without proving anything
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        install_process_hooks()
        threading.Timer(0.5, lambda: None).start()
        real_track = fetchers.track
        def spy(proc):
            ok = real_track(proc)
            # told to the test only once the session's registry holds the child, and in one piece (never half a number)
            Path({str(pidfile) + ".part"!r}).write_text(str(proc.pid))
            os.replace({str(pidfile) + ".part"!r}, {str(pidfile)!r})
            return ok
        fetchers.track = spy
        fetchers._run_bounded(["sleep", "47"], cwd=None, timeout=60)
    """)
    proc = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
    child = 0
    try:
        end = time.monotonic() + 90   # a loaded machine needs a while to import the package; only a failure waits this long
        while not pidfile.exists() and proc.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        assert pidfile.exists(), "the helper never started its child"
        child = int(pidfile.read_text())
        assert _alive(child)
        proc.send_signal(signal.SIGHUP)
        proc.wait(timeout=60)
        assert _wait_gone(child, 30), "the sleep child outlived the hangup"
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child, signal.SIGKILL)   # a failed run must not leave its sleeper behind


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_a_one_shot_command_unwinds_on_sigterm_so_its_cleanup_runs(tmp_path):
    """`unwind=True` turns SIGTERM into SystemExit(143): a `finally` (the install's scratch dir) runs."""
    ready, scratch = tmp_path / "ready", tmp_path / "scratch"
    script = textwrap.dedent(f"""
        import time
        from pathlib import Path
        from ziro.lsp.process import install_process_hooks
        install_process_hooks(unwind=True)
        scratch = Path({str(scratch)!r})
        scratch.mkdir()
        try:
            Path({str(ready)!r}).write_text("x")
            time.sleep(60)
        finally:
            scratch.rmdir()
    """)
    proc = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
    end = time.monotonic() + 15
    while not ready.exists() and time.monotonic() < end:
        time.sleep(0.05)
    assert ready.exists()
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=15) == 143
    assert not scratch.exists(), "the finally block did not run"


def test_stop_auto_update_kills_the_repair_threads_package_manager(pm):
    from ziro.plugins import autoupdate, node_deps

    d = _trusted(_npm_plugin(pm.parent / "p"))
    (pm / "pm-sleep").write_text("30")
    result: list[object] = []
    t = threading.Thread(target=lambda: result.append(node_deps.install_node_deps("local/n", d)),
                         name=autoupdate.THREAD_NAME)
    t.start()
    end = time.monotonic() + 10
    while not (pm / "pm.json").exists() and time.monotonic() < end:
        time.sleep(0.05)
    started = time.monotonic()
    autoupdate.stop_auto_update()
    t.join(timeout=10)
    assert not t.is_alive() and time.monotonic() - started < 8
    assert result and result[0].status == "failed"


def test_ending_the_session_during_an_install_does_not_wait_for_the_package_manager(pm):
    from ziro.plugins import node_deps

    d = _trusted(_npm_plugin(pm.parent / "p"))
    (pm / "pm-sleep").write_text("30")
    result: list[object] = []
    t = threading.Thread(target=lambda: result.append(node_deps.install_node_deps("local/n", d)))
    t.start()
    end = time.monotonic() + 10
    while not (pm / "pm.json").exists() and time.monotonic() < end:
        time.sleep(0.05)
    started = time.monotonic()
    proctree.cancel_session()
    t.join(timeout=10)
    assert not t.is_alive() and time.monotonic() - started < 8


def test_the_repair_pass_stops_between_plugins(pm):
    from ziro.plugins import node_deps

    d = _trusted(_npm_plugin(pm.parent / "p"))
    stop = threading.Event()
    stop.set()
    assert node_deps.ensure_enabled_node_deps(stop) == []
    assert not (d / "node_modules").exists()


# --- installs serialise ---------------------------------------------------------------------------------

def test_two_installs_of_one_plugin_never_delete_each_others_working_folder(pm):
    from ziro.plugins import node_deps

    d = _trusted(_npm_plugin(pm.parent / "p"))
    (pm / "pm-sleep").write_text("1.0")
    results: list[str] = []

    def run() -> None:
        results.append(node_deps.install_node_deps("local/n", d).status)

    first = threading.Thread(target=run)
    first.start()
    end = time.monotonic() + 10
    while not (pm / "pm.json").exists() and time.monotonic() < end:
        time.sleep(0.02)
    second = threading.Thread(target=run)                 # starts while the first npm still runs
    second.start()
    first.join(30)
    second.join(30)
    assert sorted(results) == ["installed", "present"]
    assert (d / "node_modules" / "left-pad" / "package.json").is_file()


# --- file_lock -------------------------------------------------------------------------------------------

def test_file_lock_is_one_lock_per_path_not_one_per_process(tmp_path):
    from ziro.state.fileio import file_lock

    held, release, done = threading.Event(), threading.Event(), threading.Event()

    def holder() -> None:
        with file_lock(tmp_path / "a.json"):
            held.set()
            release.wait(10)

    t = threading.Thread(target=holder)
    t.start()
    assert held.wait(5)

    def other() -> None:
        with file_lock(tmp_path / "b.json"):
            done.set()

    o = threading.Thread(target=other)
    o.start()
    assert done.wait(2), "an unrelated lock waited for a long hold"
    release.set()
    t.join(5)
    o.join(5)


def test_a_nested_file_lock_on_the_same_path_does_not_deadlock(tmp_path):
    from ziro.state.fileio import file_lock

    finished = threading.Event()

    def nested() -> None:
        with file_lock(tmp_path / "a.json"):
            with file_lock(tmp_path / "a.json"):
                finished.set()

    t = threading.Thread(target=nested, daemon=True)
    t.start()
    assert finished.wait(5), "the nested lock waited for its own outer lock"


# --- one download policy ---------------------------------------------------------------------------------

def _blocklist(plugin_env, pattern: str) -> None:
    settings = plugin_env / "userhome" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"blockedMarketplaces": [{"source": "hostPattern", "hostPattern": pattern}]}),
                        encoding="utf-8")


def _redirecting(monkeypatch, public_dns, hops):  # noqa: F811
    from ziro.plugins import fetchers

    seen: list[str] = []
    real = fetchers.vet_download_url
    monkeypatch.setattr(fetchers, "vet_download_url", lambda url: (None, "93.184.216.34"))

    def handler(req):
        seen.append(str(req.headers.get("host")))
        host = str(req.headers.get("host"))
        if host in hops:
            return httpx.Response(302, headers={"location": hops[host]})
        return httpx.Response(200, content=b"payload")

    _client(monkeypatch, handler)
    return seen, real


def test_an_archive_download_judges_every_redirect_hop(plugin_env, monkeypatch, public_dns):  # noqa: F811
    from ziro.plugins import fetchers

    _blocklist(plugin_env, r"^cdn\.evil\.example$")
    seen, _ = _redirecting(monkeypatch, public_dns, {"good.example": "https://cdn.evil.example/x.zip"})
    with pytest.raises(fetchers.FetchError, match="blocked|not allowed"):
        fetchers.download("https://good.example/a.zip", max_bytes=1000, timeout=5)
    assert seen == ["good.example"]                                    # the blocked host was never asked


def test_a_url_marketplace_download_judges_every_redirect_hop(plugin_env, monkeypatch, public_dns, tmp_path):  # noqa: F811
    from ziro.plugins import fetchers

    _blocklist(plugin_env, r"^cdn\.evil\.example$")
    seen, _ = _redirecting(monkeypatch, public_dns, {"good.example": "https://cdn.evil.example/m.json"})
    with pytest.raises(fetchers.FetchError):
        fetchers.fetch_marketplace_json("https://good.example/m.json", tmp_path)
    assert "cdn.evil.example" not in seen


def test_a_dependency_source_is_judged_before_git_contacts_it(deps, monkeypatch):  # noqa: F811
    from ziro.plugins import installer, marketplace

    calls: list[str] = []
    monkeypatch.setattr(installer, "_git_tags", lambda url, pattern: calls.append(url) or [])
    real = marketplace.spec_refusal
    monkeypatch.setattr(marketplace, "spec_refusal",
                        lambda spec, name, **kw: "blocked by policy" if "dep.git" in (spec.url or "") else real(spec, name, **kw))
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert calls == []                                                 # no ls-remote for a refused source
    assert "blocked by policy" in res.notes


# --- git transports ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("source", [
    "http://example.com/m.git", "git://example.com/m.git", "file:///tmp/m.git", "ext::sh -c id", "/tmp/m.git"])
def test_marketplace_add_refuses_plaintext_and_local_git_remotes(plugin_env, source):
    from ziro.plugins import marketplace

    with pytest.raises(marketplace.MarketplaceRefused):
        marketplace.add_marketplace("evilmk", source)
    assert "evilmk" not in marketplace.list_marketplaces()


@pytest.mark.parametrize("source", ["https://example.com/m.git", "git@example.com:o/m.git", "ssh://git@example.com/o/m.git"])
def test_marketplace_add_accepts_https_and_ssh_git_remotes(plugin_env, source):
    from ziro.plugins import marketplace

    marketplace.add_marketplace("okmk", source)
    assert "okmk" in marketplace.list_marketplaces()


def test_git_speaks_only_https_and_ssh(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    work = plugin_tree(plugin_env / "src", "dep")
    commit_all(work, "v1")
    bare = bare_repo(work, plugin_env / "dep.git")
    monkeypatch.setattr(fetchers, "GIT_CONFIG_EXTRA", ())            # the production config
    with pytest.raises(subprocess.CalledProcessError) as exc:
        fetchers.run_git(["ls-remote", bare.as_uri()])
    assert "not allowed" in (exc.value.stderr or "")
    monkeypatch.setattr(fetchers, "GIT_CONFIG_EXTRA", ("protocol.file.allow=always",))
    assert fetchers.run_git(["ls-remote", bare.as_uri()]).stdout          # the test seam still works


# --- downloads behind a proxy ------------------------------------------------------------------------------

def test_no_proxy_is_matched_against_the_original_host(monkeypatch):
    from ziro.plugins.fetchers import https_proxy_for

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:3128")
    monkeypatch.setenv("NO_PROXY", "good.example,.internal")
    assert https_proxy_for("https://good.example/a") is None
    assert https_proxy_for("https://api.internal/a") is None
    assert https_proxy_for("https://other.example/a") == "http://proxy.corp:3128"
    monkeypatch.delenv("HTTPS_PROXY")
    assert https_proxy_for("https://other.example/a") is None


def test_a_malformed_proxy_setting_fails_clearly_and_never_echoes_it(monkeypatch):
    from ziro.plugins.fetchers import FetchError, https_proxy_for

    monkeypatch.setenv("HTTPS_PROXY", "ftp://user:hunter2@proxy.corp")
    with pytest.raises(FetchError, match="HTTPS_PROXY") as exc:
        https_proxy_for("https://other.example/a")
    assert "hunter2" not in str(exc.value)


def test_a_download_through_a_proxy_names_the_host_and_a_direct_one_is_pinned(monkeypatch, public_dns):  # noqa: F811
    from ziro.plugins import fetchers

    urls: list[str] = []

    def handler(req):
        urls.append(str(req.url))
        return httpx.Response(200, content=b"ok")

    _client(monkeypatch, handler)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:3128")
    monkeypatch.setenv("NO_PROXY", "other.example")
    assert fetchers.download("https://good.example/a", max_bytes=100, timeout=5, hop_check=lambda u: "") == b"ok"
    assert fetchers.download("https://other.example/a", max_bytes=100, timeout=5, hop_check=lambda u: "") == b"ok"
    assert urls[0].startswith("https://good.example/")                  # through the proxy: the name, vetted first
    assert urls[1].startswith("https://93.184.216.35")                  # direct: the pinned address


def test_the_proxy_client_is_built_with_the_environment_proxy(monkeypatch, public_dns):  # noqa: F811
    from ziro.plugins import fetchers

    made: list[dict] = []

    class Boom(Exception):
        pass

    class FakeClient:
        def __init__(self, **kw):
            made.append(kw)

        def stream(self, *a, **k):
            raise httpx.ConnectError("no network in tests")

        def close(self):
            pass

    monkeypatch.setattr(fetchers, "_HTTP_TRANSPORT", None)
    monkeypatch.setattr(httpx, "Client", FakeClient)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:3128")
    monkeypatch.delenv("NO_PROXY", raising=False)
    with pytest.raises(fetchers.FetchError, match="ConnectError"):
        fetchers.download("https://good.example/a", max_bytes=100, timeout=5, hop_check=lambda u: "")
    assert any(kw.get("proxy") == "http://proxy.corp:3128" for kw in made)
    assert all(kw.get("trust_env") is False for kw in made)


# --- the environment of a plugin's children ----------------------------------------------------------------

def test_a_plugin_stdio_server_never_inherits_provider_keys(monkeypatch):
    from ziro.tools.mcp_client import _child_env

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-PROVIDER")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "lf-SECRET")
    monkeypatch.setenv("ZIRO_SOMETHING", "x")
    plugin_env_ = _child_env({"plugin_id": "mk/foo", "env": {"OWN": "1"}})
    assert plugin_env_["OWN"] == "1" and "PATH" in plugin_env_
    assert not {"OPENROUTER_API_KEY", "LANGFUSE_SECRET_KEY", "ZIRO_SOMETHING"} & set(plugin_env_)
    user_env = _child_env({"env": {"OWN": "1"}})                         # a server the user configured is unchanged
    assert user_env["OPENROUTER_API_KEY"] == "sk-or-PROVIDER"


def test_the_headers_helper_env_is_the_allowlist(monkeypatch):
    from ziro.tools.mcp_client import _helper_env

    monkeypatch.setenv("GH_PAT", "ghp_x")
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h/db")
    env = _helper_env({"url": "https://h/mcp", "headers_helper_server": "s", "headers_helper_cwd": "/x"})
    assert "GH_PAT" not in env and "DATABASE_URL" not in env and env["CLAUDE_CODE_MCP_SERVER_NAME"] == "s"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_a_timed_out_headers_helper_loses_its_grandchildren_too(tmp_path, monkeypatch):
    from tests.test_mcp_headers_helper import _cfg, _script
    from ziro.tools import mcp_client

    pidfile = tmp_path / "grandchild.pid"
    body = (f"import subprocess, sys, time\n"
            f"p = subprocess.Popen(['sleep', '47'])\n"
            f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
            f"time.sleep(60)\n")
    monkeypatch.setattr(mcp_client, "_HELPER_TIMEOUT_S", 1.0)
    with pytest.raises(mcp_client.HeadersHelperError, match="timed out"):
        asyncio.run(mcp_client._run_headers_helper(_cfg(_script(tmp_path, body), tmp_path)))
    assert _wait_gone(int(pidfile.read_text())), "the helper's child outlived the timeout"
