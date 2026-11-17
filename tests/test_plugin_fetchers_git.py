"""PR 5 Task 3: the plugin source fetchers (git kinds, git-subdir, the SSH probe).

Fully offline: every git remote is a local bare repo and the ``ssh`` binary is a
fake on ``PATH``. Nothing here touches the network.
"""

import hashlib
import os
import subprocess

import pytest

from tests.plugin_fx import bare_repo, commit_all, fake_bin, git, plugin_env, plugin_tree, push  # noqa: F401


@pytest.fixture
def remote(plugin_env):
    work = plugin_tree(plugin_env / "src", "gp", version=None)
    sha1 = commit_all(work, "one")
    bare = bare_repo(work, plugin_env / "gp.git")
    (work / "NEW.md").write_text("two", encoding="utf-8")
    sha2 = commit_all(work, "two")
    push(work, bare)
    return bare, sha1, sha2


def test_ref_fetch_is_shallow_and_reports_head(remote, plugin_env):
    from ziro.plugins.fetchers import SourceSpec, fetch

    bare, _, sha2 = remote
    dest = plugin_env / "d1"
    assert fetch(SourceSpec("git", url=str(bare), ref="main"), dest) == sha2
    assert (dest / "NEW.md").is_file() and (dest / ".git" / "shallow").is_file()


def test_sha_pin_is_full_clone_at_that_commit(remote, plugin_env):
    from ziro.plugins.fetchers import SourceSpec, fetch

    bare, sha1, _ = remote
    dest = plugin_env / "d2"
    assert fetch(SourceSpec("git", url=str(bare), ref="main", sha=sha1), dest) == sha1
    assert not (dest / "NEW.md").exists() and not (dest / ".git" / "shallow").exists()


def test_git_subdir_copies_only_the_subdir(plugin_env):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    mono = plugin_env / "mono"
    plugin_tree(mono / "plugins", "foo")
    (mono / "other").mkdir()
    (mono / "other" / "x.txt").write_text("x", encoding="utf-8")
    bare = bare_repo(mono, plugin_env / "mono.git")
    dest = plugin_env / "d3"
    sha = fetch(SourceSpec("git-subdir", url=str(bare), path="plugins/foo"), dest)
    assert (dest / ".claude-plugin" / "plugin.json").is_file() and not (dest / "other").exists()
    assert len(sha) == 40
    for bad in ("../x", "/abs", "a\\b", "plugins/missing"):
        with pytest.raises(FetchError):
            fetch(SourceSpec("git-subdir", url=str(bare), path=bad), plugin_env / f"bad{abs(hash(bad))}")


def test_run_git_is_non_interactive(monkeypatch):
    from ziro.plugins import fetchers

    seen = {}

    class FakePopen:
        returncode = 0

        def __init__(self, cmd, **kw):
            seen.update(cmd=cmd, env=kw.get("env"), new_session=kw.get("start_new_session"))

        def communicate(self, timeout=None):
            seen["timeout"] = timeout
            return "", ""

    # ``run_git`` -> ``git_env`` shells out for the git version and for the
    # credential-only config; both caches are cold in a fresh process and both
    # go through ``subprocess.run`` (which uses ``Popen`` as a context manager).
    # Pin them so the fake only ever sees the command under test.
    monkeypatch.setattr(fetchers, "git_version", lambda: (2, 40))
    monkeypatch.setattr(fetchers, "_git_config_file", lambda: "")
    monkeypatch.setattr(fetchers.subprocess, "Popen", FakePopen)
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i k")
    fetchers.run_git(["status"])
    assert seen["cmd"][:3] == ["git", "-c", "core.fsmonitor=false"]
    env = seen["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "never"
    assert env["GIT_SSH_COMMAND"] == "ssh -i k -o BatchMode=yes" and seen["timeout"] == 300.0
    assert env["GIT_ASKPASS"] == "" and seen["new_session"] is (os.name != "nt")


def test_compute_version_order():
    from ziro.plugins.fetchers import SourceSpec, compute_version

    sha = "a" * 40
    g = SourceSpec("git", url="u")
    assert compute_version("1.2.0", "9", g, sha) == "1.2.0"
    assert compute_version("", "0.3", g, sha) == "0.3"
    assert compute_version("", "", g, sha) == "a" * 12
    sub = SourceSpec("git-subdir", url="u", path="plugins/foo")
    assert compute_version("", "", sub, sha) == "a" * 12 + "-" + hashlib.sha256(b"plugins/foo").hexdigest()[:8]
    assert compute_version("", "", SourceSpec("archive", url="u"), "b" * 64) == "b" * 12
    assert compute_version("", "", SourceSpec("local", path="p"), "") == "unknown"
    assert compute_version("", "", SourceSpec("npm", package="p"), "") == "unknown"


_SSH_OK = "import sys,pathlib,os\npathlib.Path(os.environ['SSH_MARK']).write_text('ran')\nsys.stderr.write('Hi u! You have successfully authenticated, but GitHub does not provide shell access.\\n')\nsys.exit(1)\n"
_SSH_BAD = "import sys\nsys.stderr.write('Permission denied (publickey).\\n')\nsys.exit(255)\n"


@pytest.mark.parametrize("script,expected", [(_SSH_OK, "git@github.com:o/r.git"), (_SSH_BAD, "https://github.com/o/r.git")])
def test_ssh_probe(plugin_env, monkeypatch, script, expected):
    from ziro.plugins import fetchers

    bindir = fake_bin(plugin_env / "bin", "ssh", script)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("SSH_MARK", str(plugin_env / "mark"))
    monkeypatch.delenv("ZIRO_PLUGIN_PREFER_HTTPS")
    fetchers.ssh_github_ok.cache_clear()
    assert fetchers.github_clone_url("o/r") == expected


@pytest.mark.parametrize("var", ["ZIRO_PLUGIN_PREFER_HTTPS", "CLAUDE_CODE_PLUGIN_PREFER_HTTPS"])
def test_prefer_https_skips_probe(plugin_env, monkeypatch, var):
    from ziro.plugins import fetchers

    monkeypatch.setenv("PATH", str(fake_bin(plugin_env / "bin", "ssh", _SSH_OK)))
    monkeypatch.setenv("SSH_MARK", str(plugin_env / "mark"))
    monkeypatch.delenv("ZIRO_PLUGIN_PREFER_HTTPS")
    monkeypatch.setenv(var, "1")
    fetchers.ssh_github_ok.cache_clear()
    assert fetchers.github_clone_url("o/r") == "https://github.com/o/r.git"
    assert not (plugin_env / "mark").exists()


# --- the security guards (every one has a negative test) --------------------

_BAD_REFS = ["--upload-pack=touch /tmp/pwn", "-x", "--force", "main;rm -rf /", "a b", "a..b", "refs/heads/"]
_BAD_URLS = [
    "--upload-pack=touch /tmp/pwn",
    "-x",
    "ext::sh -c 'touch /tmp/pwn'",
    "file::/etc/passwd",
    "ext::",
    "https://host/r.git\n--upload-pack=x",
]
_BAD_SHAS = ["abc", "z" * 40, "a" * 39, "a" * 41, "--upload-pack=x"]


@pytest.mark.parametrize("ref", _BAD_REFS)
def test_a_ref_that_could_be_an_option_is_refused(remote, plugin_env, ref):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    bare, _, _ = remote
    dest = plugin_env / "bad-ref"
    with pytest.raises(FetchError):
        fetch(SourceSpec("git", url=str(bare), ref=ref), dest)
    assert not dest.exists()


@pytest.mark.parametrize("url", _BAD_URLS)
def test_a_url_that_could_be_an_option_is_refused(plugin_env, url):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    dest = plugin_env / "bad-url"
    with pytest.raises(FetchError):
        fetch(SourceSpec("git", url=url), dest)
    assert not dest.exists()


@pytest.mark.parametrize("sha", _BAD_SHAS)
def test_a_sha_that_is_not_a_commit_id_is_refused(remote, plugin_env, sha):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    bare, _, _ = remote
    dest = plugin_env / "bad-sha"
    with pytest.raises(FetchError):
        fetch(SourceSpec("git", url=str(bare), sha=sha), dest)
    assert not dest.exists()


def test_git_runs_from_an_argv_list_and_never_a_shell(remote, plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    bare, _, _ = remote
    seen: list[list[str]] = []

    class FakePopen:
        returncode = 0

        def __init__(self, cmd, **kw):
            seen.append(list(cmd))
            assert kw.get("shell") in (None, False)

        def communicate(self, timeout=None):
            return "a" * 40 + "\n", ""

    # the cached probes (the git version and the credential config) are answered
    # before the fake is in place: they use ``subprocess.run`` (the context
    # manager protocol), so the test does not depend on which other test warmed
    # those caches first.
    fetchers.git_version()
    fetchers._git_config_file()
    monkeypatch.setattr(fetchers.subprocess, "Popen", FakePopen)
    fetchers.fetch(fetchers.SourceSpec("git", url=str(bare)), plugin_env / "d")
    clone = seen[0]
    assert clone[:3] == ["git", "-c", "core.fsmonitor=false"] and "clone" in clone
    assert "protocol.allow=never" in clone and "protocol.https.allow=always" in clone
    # the url and the destination are separate argv elements after "--": a url can
    # never be read as an option, and nothing is ever handed to a shell.
    assert "--" in clone
    url_at = clone.index("--")
    assert clone[url_at + 1].endswith(bare.as_posix())  # a file:// url, with slashes on Windows too
    assert clone[url_at + 2] == str(plugin_env / "d")


def test_a_fetch_error_never_leaks_a_credential(remote, plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    bare, _, _ = remote

    def boom(args, **kw):
        raise subprocess.CalledProcessError(
            128, "git", stderr="fatal: unable to access 'https://user:s3cr3t@example.com/r.git': denied\n")

    monkeypatch.setattr(fetchers, "run_git", boom)
    with pytest.raises(fetchers.FetchError) as exc:
        fetchers.fetch(fetchers.SourceSpec("git", url=str(bare)), plugin_env / "d")
    assert "s3cr3t" not in str(exc.value)
    assert "***" in str(exc.value)


def test_git_subdir_refuses_a_symlink_out_of_the_checkout(plugin_env):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    work = plugin_env / "mono"
    (work / "real").mkdir(parents=True)
    (work / "real" / "x.txt").write_text("x", encoding="utf-8")
    outside = plugin_env / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    (work / "link").symlink_to(outside, target_is_directory=True)
    bare = bare_repo(work, plugin_env / "mono.git")
    dest = plugin_env / "out"
    with pytest.raises(FetchError):
        fetch(SourceSpec("git-subdir", url=str(bare), path="link"), dest)
    assert not dest.exists()
    assert (outside / "secret.txt").is_file()


def test_fetch_refuses_an_existing_destination_and_keeps_it(plugin_env):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    src = plugin_tree(plugin_env / "src", "p")
    dest = plugin_env / "d"
    dest.mkdir()
    (dest / "keep.txt").write_text("k", encoding="utf-8")
    with pytest.raises(FetchError):
        fetch(SourceSpec("local", path=str(src)), dest)
    assert (dest / "keep.txt").is_file()


def test_fetch_accepts_an_existing_empty_destination(plugin_env):
    """git clones into an empty directory; the local copy must behave the same."""
    from ziro.plugins.fetchers import SourceSpec, fetch

    src = plugin_tree(plugin_env / "src", "p")
    dest = plugin_env / "d"
    dest.mkdir()
    fetch(SourceSpec("local", path=str(src)), dest)
    assert (dest / ".claude-plugin" / "plugin.json").is_file()


def test_a_failed_fetch_leaves_no_tree_behind(remote, plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    bare, _, _ = remote

    def boom(args, **kw):
        raise subprocess.CalledProcessError(128, "git", stderr="fatal: nope\n")

    monkeypatch.setattr(fetchers, "run_git", boom)
    dest = plugin_env / "d"
    with pytest.raises(fetchers.FetchError):
        fetchers.fetch(fetchers.SourceSpec("git", url=str(bare)), dest)
    assert not dest.exists()


def test_a_local_source_is_copied(plugin_env):
    from ziro.plugins.fetchers import SourceSpec, fetch

    src = plugin_tree(plugin_env / "src", "p")
    dest = plugin_env / "d"
    assert fetch(SourceSpec("local", path=str(src)), dest) == ""
    assert (dest / ".claude-plugin" / "plugin.json").is_file()


def test_a_missing_local_source_is_a_fetch_error(plugin_env):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    with pytest.raises(FetchError):
        fetch(SourceSpec("local", path=str(plugin_env / "nope")), plugin_env / "d")


# --- the spec shape ----------------------------------------------------------

def test_source_spec_round_trips_through_json():
    from ziro.plugins.fetchers import SourceSpec

    spec = SourceSpec(
        "git-subdir", url="https://example.com/r.git", path="plugins/foo", ref="v1",
        sha="a" * 40, sha256="b" * 64, package="p", version="1.2.3",
        registry="https://registry.example", command=("sh", "-c", "x"),
        headers=(("X-Tok", "t"),), headers_helper="helper.sh",
    )
    again = SourceSpec.from_json(spec.to_json())
    assert again == spec


def test_source_spec_display():
    from ziro.plugins.fetchers import SourceSpec

    assert SourceSpec("git", url="https://x/r.git").display() == "https://x/r.git"
    assert SourceSpec("git-subdir", url="https://x/r.git", path="p/f").display() == "https://x/r.git#p/f"
    assert SourceSpec("archive", url="https://x/a.zip").display() == "https://x/a.zip"
    assert SourceSpec("npm", package="p").display() == "p"
    assert SourceSpec("npm", package="p", version="1.0.0").display() == "p@1.0.0"
    assert SourceSpec("local", path="/tmp/p").display() == "/tmp/p"
    assert SourceSpec("command", command="sh -c x").display() == "sh -c x"
    assert SourceSpec("command", command=("sh", "-c", "x")).display() == "sh -c x"


def test_the_installer_keeps_its_containment_guard(plugin_env, monkeypatch):
    from ziro.plugins import fetchers, installer

    called: list[Path] = []
    monkeypatch.setattr(fetchers, "rmtree", lambda p: called.append(p))
    plugins = installer._plugins_dir("user")
    child = plugins / "slot"
    child.mkdir(parents=True)
    installer._rmtree(child, root=plugins)
    assert called == [child]
    outside = plugin_env / "outside"
    outside.mkdir()
    installer._rmtree(outside, root=plugins)
    assert called == [child]  # refused: not a strict child of the plugins dir


def test_the_installer_uses_the_fetchers_for_its_fetch(plugin_env):
    from ziro.plugins import fetchers, installer

    assert installer._fetch is fetchers.fetch_raw
    assert installer._looks_git is fetchers.looks_git
