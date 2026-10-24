"""Shared offline fixtures for the PR 5 plugin marketplace/installer tests.

Everything here is hermetic: no network, no real ``npm``/``bun``/``ssh`` (the
``fake_bin`` helper writes a fake executable into a bindir that the CALLER puts
on ``PATH``), no real ``~/.claude`` (the ``plugin_env`` fixture points
``HOME``/``USERPROFILE``/``CLAUDE_CONFIG_DIR`` at tmp) and no real ``~/.ziro``
(``ZIRO_HOME``).
"""
from __future__ import annotations

import importlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

GIT = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "init.defaultBranch=main",
       "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]
SWITCHES = ("ZIRO_STRICT_SECURITY", "ZIRO_TRUST_ALL", "ZIRO_DISABLE_PLUGIN_AUTOUPDATE",
            "DISABLE_AUTOUPDATER", "DISABLE_UPDATES", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
            "FORCE_AUTOUPDATE_PLUGINS", "CLAUDE_CODE_PLUGIN_PREFER_HTTPS")


@pytest.fixture
def plugin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "userhome"
    home.mkdir()
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "ziro"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))   # PR 4's cc_settings reads here
    monkeypatch.setenv("ZIRO_PLUGIN_PREFER_HTTPS", "1")
    for k in SWITCHES:
        monkeypatch.delenv(k, raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    from ziro.plugins import discovery
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    try:
        fetchers = importlib.import_module("ziro.plugins.fetchers")
        fetchers.ssh_github_ok.cache_clear()
        # every offline remote is a local repository: the one place the file protocol is switched back on
        monkeypatch.setattr(fetchers, "GIT_CONFIG_EXTRA", ("protocol.file.allow=always",))
    except ImportError:  # before Task 3
        pass
    return tmp_path


def plugin_tree(root: Path, name: str, *, version: str | None = "1.0.0",
                dangerous: bool = False, manifest: bool = True) -> Path:
    d = root / name
    (d / "skills" / "s1").mkdir(parents=True)
    (d / "skills" / "s1" / "SKILL.md").write_text("---\nname: s1\ndescription: d\n---\nbody\n", encoding="utf-8")
    if manifest:
        m: dict[str, str] = {"name": name}
        if version:
            m["version"] = version
        (d / ".claude-plugin").mkdir()
        (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(m), encoding="utf-8")
    if dangerous:
        (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"command": "uvx", "args": ["x"]}}}),
                                     encoding="utf-8")
    return d


def git(*args: str, cwd: Path) -> str:
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit_all(work: Path, msg: str = "c") -> str:
    if not (work / ".git").exists():
        git("init", "-q", cwd=work)
    git("add", "-A", cwd=work)
    git("commit", "-qm", msg, cwd=work)
    return git("rev-parse", "HEAD", cwd=work)


def bare_repo(work: Path, dest: Path) -> Path:
    """Commit ``work`` (when dirty or not yet a repo) and clone it bare to ``dest`` (name it ``*.git``)."""
    if not (work / ".git").exists() or git("status", "--porcelain", cwd=work):
        commit_all(work)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(dest)], check=True, capture_output=True)
    return dest


def push(work: Path, bare: Path, *, tags: bool = False) -> None:
    git("push", "-q", str(bare), "HEAD:refs/heads/main", cwd=work)
    if tags:
        git("push", "-q", str(bare), "--tags", cwd=work)


def marketplace_dir(root: Path, name: str, plugins: list[dict], **top: object) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": name, "plugins": plugins, **top}), encoding="utf-8")
    return d


def fake_bin(bindir: Path, name: str, script: str) -> Path:
    """An executable ``name`` on ``bindir`` that runs ``script`` (Python) with this interpreter."""
    bindir.mkdir(parents=True, exist_ok=True)
    py = bindir / f"_{name}.py"
    py.write_text(script, encoding="utf-8")
    if os.name == "nt":
        (bindir / f"{name}.cmd").write_text(f'@"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
    else:
        sh = bindir / name
        sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n', encoding="utf-8")
        sh.chmod(sh.stat().st_mode | stat.S_IEXEC)
    return bindir


def git_url_rewrite(monkeypatch: pytest.MonkeyPatch, base: Path, prefix: str = "https://") -> None:
    """Make git rewrite every ``prefix`` url to ``base`` (an offline remote).

    The rule travels as Ziro's own ``-c`` option, never as an environment
    variable: the git environment is scrubbed of the command-line scope config
    (GIT_CONFIG_COUNT and friends), so a test cannot smuggle git config in
    through it."""
    from ziro.plugins import fetchers

    entry = f"url.{base.as_posix()}/.insteadOf={prefix}"
    # the offline remote is a local repository: the one place the file protocol is switched back on
    monkeypatch.setattr(fetchers, "GIT_CONFIG_EXTRA", (entry, "protocol.file.allow=always"))


def consent_ledger(pid: str, d: Path, decision: str = "install", **flags: object) -> Path:
    """Write the install-ledger record of a consent to the tree ``d`` (what
    ``installer.commit`` writes), so the Node-packages gate can see it."""
    from ziro.core import trust
    from ziro.plugins import installer

    entry: dict[str, object] = {
        "path": str(d), "trusted": False, "pending_trust": False, "consent": decision,
        "content_hash": trust.plugin_content_hash(d), **flags}
    assert installer._update_ledger(lambda data: installer._set_entry(data, pid, entry))
    return d
