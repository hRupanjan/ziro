"""Test harness helpers.

The repo has no ``pytest-asyncio`` dependency; existing async tests wrap their
coroutine in an explicit ``asyncio.run`` helper. This hook lets a plain
``async def test_*`` (used by ``tests/test_subagents.py``) run without that
boilerplate: when pytest hits a coroutine test function, execute it via
``asyncio.run``. Sync tests are untouched (the hook returns ``None`` and pytest
falls back to its normal call path).
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import os
import re
import shutil
import sys
import tempfile

import pytest

from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError


class _MemoryKeyring(KeyringBackend):
    """PR 4: the in-memory OS credential store every test sees (never the real one).

    Defined once (not per test): the class body ran for every one of the ~5 450
    tests, which is setup cost nobody needs. A test that needs the no-backend path
    sets ``keyring.backends.fail.Keyring`` itself; the previous backend is restored
    either way. Subprocesses get the fail backend through the env, so they can never
    reach the real store."""

    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        if self.store.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


# Collection imports modules that read the home at import (the custom provider
# registry, ``paths.USER_ROOT``) before any fixture runs, so the whole session
# starts on an empty home and never reads the developer's real ``~/.ziro``.
_SESSION_HOME = tempfile.mkdtemp(prefix="ziro-session-home-")
os.environ["ZIRO_HOME"] = _SESSION_HOME

# Empty, not unset: a ``.env`` never overrides a variable that exists, so no test
# (or its subprocesses) traces into the developer's real Langfuse project.
if not os.environ.get("ZIRO_EVALS"):
    for _var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        os.environ[_var] = ""

_CLAUDE_HOME_SEQ = itertools.count()


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    func = pyfuncitem.obj
    if inspect.iscoroutinefunction(func):
        sig = inspect.signature(func)
        kwargs = {n: pyfuncitem.funcargs[n] for n in sig.parameters if n in pyfuncitem.funcargs}
        asyncio.run(func(**kwargs))
        return True
    return None


_MAX_NODEID_CHARS = 20_000


def pytest_configure(config):
    """The deepeval pytest plugin prints every skip as ``rich.print(f"Test {nodeid} ...")``, which parses a
    parametrized id such as ``test[/abs.txt]`` as markup and dies with ``MarkupError`` in the terminal
    summary, hiding the whole result. Windows skips far more tests (symlinks, POSIX), so it showed up
    there; print the line as plain text."""
    try:
        from deepeval.plugins import plugin
    except Exception:  # noqa: BLE001 - no deepeval, nothing to patch
        return
    if hasattr(plugin, "print"):
        plugin.print = print


def pytest_unconfigure(config):
    shutil.rmtree(_SESSION_HOME, ignore_errors=True)


def pytest_collection_finish(session):
    """A node id lands in an environment variable (the deepeval plugin sets one per test), and Windows
    refuses a value over 32767 characters: one parametrize over a 200k-char payload killed the whole
    xdist run with an INTERNALERROR. Give a big payload a short ``ids=``."""
    too_long = [i.nodeid[:120] for i in session.items if len(i.nodeid) > _MAX_NODEID_CHARS]
    if too_long:
        raise pytest.UsageError(f"test ids over {_MAX_NODEID_CHARS} chars (pass ids=): {too_long}")


@pytest.fixture(autouse=True)
def _windows_os_kill_zero_is_a_probe(monkeypatch):
    """POSIX ``os.kill(pid, 0)`` asks whether a process exists. On Windows ``os.kill`` with any signal
    that is not CTRL_C_EVENT / CTRL_BREAK_EVENT calls ``TerminateProcess``, so the "is it gone yet?" probes
    of the process tests killed the very child they were checking (and a dead pid raised a bare
    ``OSError``, not ``ProcessLookupError``). Give signal 0 its POSIX meaning."""
    if sys.platform != "win32":
        return
    import psutil

    real_kill = os.kill

    def kill(pid: int, sig: int) -> None:
        if sig == 0:
            if not psutil.pid_exists(pid):
                raise ProcessLookupError(3, "No such process")
            return
        real_kill(pid, sig)

    monkeypatch.setattr(os, "kill", kill)


_POSIX_ONLY_OS = re.compile(r"module 'os' has no attribute '(mkfifo|getpgid|killpg|setsid|geteuid|getuid|getgid|fork)'")
_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))


def _raised_in_the_tests(excinfo) -> bool:
    """Whether the innermost frame of the exception is in this directory (a test or its helper)."""
    return os.path.abspath(str(excinfo.traceback[-1].path)).startswith(_TESTS_DIR)


def _through_product_code(excinfo) -> bool:
    """Whether any frame of the exception is in the engine or the CLI (a test that only calls ``Path.symlink_to``
    passes through the standard library, which is fine)."""
    import ziro
    import ziro_cli

    roots = tuple(os.path.dirname(os.path.abspath(m.__file__)) for m in (ziro, ziro_cli) if m.__file__)
    return any(os.path.abspath(str(entry.path)).startswith(roots) for entry in excinfo.traceback)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Creating a symlink on Windows needs Developer Mode or an elevated shell (WinError 1314). A test whose
    fixture cannot build its link is skipped, as the tests that already guard themselves are, instead of
    failing with an environment error. Only the test's own failure is converted: product code that probes
    for symlinks and handles the error is untouched."""
    outcome = yield
    report = outcome.get_result()
    if sys.platform == "win32" and report.failed and call.excinfo is not None:
        exc = call.excinfo.value
        reason = None
        if isinstance(exc, OSError) and getattr(exc, "winerror", 0) == 1314 and not _through_product_code(call.excinfo):
            reason = "no symlink privilege (turn on Developer Mode)"
        elif (isinstance(exc, AttributeError) and _POSIX_ONLY_OS.search(str(exc))
              and _raised_in_the_tests(call.excinfo)):
            # Only when the test itself reached for it: an AttributeError from product code is the bug
            # this sweep looks for and must stay a failure.
            reason = f"POSIX-only API: {exc}"
        if reason:
            report.outcome = "skipped"
            report.longrepr = (str(item.path), item.location[1] or 0, f"Skipped: {reason}")


@pytest.fixture(autouse=True)
def _home_is_userprofile_on_windows(monkeypatch):
    """The tests isolate the home folder with ``monkeypatch.setenv("HOME", ...)``. ``os.path.expanduser`` and
    ``Path.home`` read ``USERPROFILE`` on Windows and ignore ``HOME``, so on Windows those tests did not
    isolate anything (and a ``~`` expanded to the real home). Setting ``HOME`` sets ``USERPROFILE`` too."""
    if sys.platform != "win32":
        return
    real_setenv = pytest.MonkeyPatch.setenv

    def setenv(self, name, value, prepend=None):
        real_setenv(self, name, value, prepend)
        if name == "HOME":
            real_setenv(self, "USERPROFILE", value)

    monkeypatch.setattr(pytest.MonkeyPatch, "setenv", setenv)


@pytest.fixture(autouse=True)
def _snapshots_linux_only(request):
    """Textual SVG snapshots are platform-specific: font-metric rounding and the
    Rich ``terminal-<id>`` content hash differ across OSes, so a baseline
    generated on one platform fails the byte-comparison on another. The committed
    baselines are generated on the **Linux CI runner** (``pytest
    tests/test_*_snapshots.py --snapshot-update`` on Linux), so any ``snap_compare``
    test would spuriously fail on a Windows/macOS dev machine. Skip them off Linux;
    CI (Linux) still runs them. Regenerate baselines on Linux (or WSL) after a UI
    change. See docs — AGENTS.md "UI snapshots (Linux-only)"."""
    if "snap_compare" in request.fixturenames and sys.platform != "linux":
        pytest.skip("Textual SVG snapshots run on Linux (CI) only; baselines are Linux-generated")


@pytest.fixture(autouse=True)
def _neutralize_llm_env(monkeypatch):
    """Isolate every test from machine-level *or* cross-test-leaked LLM env vars
    (a developer's ``~/.ziro/.env`` pinning a non-openrouter default; a test that
    sets one via ``os.environ``/``persist_env`` without cleanup). Most tests
    assume the OpenRouter default provider and no reasoning effort; a polluted env
    would flip ``get_default_provider()`` (→ an ``AnthropicAdapter`` where
    OpenRouter is expected) or ``get_reasoning_effort_default()``. A test that
    needs a specific value sets it via ``monkeypatch.setenv``, which overrides."""
    for _var in (
        "ZIRO_LLM_PROVIDER",
        "ZIRO_REASONING_EFFORT",
        "OPENROUTER_REASONING_EFFORT",
        "ZIRO_PLUGIN_PREFER_HTTPS",
        "ZIRO_PLUGIN_DIRS",  # names plugin code to load: a developer's exported value must not reach a test
    ):
        monkeypatch.delenv(_var, raising=False)


@pytest.fixture(autouse=True)
def _disable_update_check(monkeypatch):
    """Keep the TUI's background PyPI update check (``ziro.core.update_check``,
    fired on ``attach_runner``) from doing a live network call in any test. The
    dedicated ``test_update_check.py`` monkeypatches the internals it needs, so
    this global opt-out never hides its own coverage."""
    monkeypatch.setenv("ZIRO_NO_UPDATE_CHECK", "1")


@pytest.fixture(autouse=True)
def _no_plugin_autoupdate_thread(request, monkeypatch):
    """``TurnRunner.run_turn`` starts the plugin auto-update thread once per process; no
    test may spawn it (it would touch the real plugin ledger). Its own tests reset the flag."""
    if request.module.__name__.rsplit(".", 1)[-1] == "test_plugin_autoupdate":
        return
    from ziro.plugins import autoupdate

    monkeypatch.setattr(autoupdate, "_SCHEDULED", True)


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch):
    """PR 4: every test sees an in-memory OS credential store, never the real
    one. A test that needs the no-backend path sets keyring.backends.fail.Keyring
    itself; the previous backend is restored either way. Subprocesses get the
    fail backend through the env, so they can never reach the real store."""
    import keyring
    from keyring import core as keyring_core

    # Read the private slot instead of get_keyring(): no backend auto-discovery (D-Bus probe) per test.
    previous = keyring_core._keyring_backend
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
    backend = _MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring_core._keyring_backend = previous


@pytest.fixture(autouse=True)
def _isolate_claude_code_settings(monkeypatch, tmp_path_factory):
    """PR 4: Claude Code settings are read from a per-test empty dir, and the
    project layer (the repo commits its own .claude/settings.json) is off unless
    a test patches ziro.plugins.cc_settings.default_project_dir itself.

    The dir is NOT created: a test that writes settings creates it (and only it),
    so the per-test cost is a path, not a mkdir for every test in the suite."""
    home = tmp_path_factory.getbasetemp() / f"claude-home-{next(_CLAUDE_HOME_SEQ)}"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    import ziro.plugins.cc_settings as _ccs

    monkeypatch.setattr(_ccs, "default_project_dir", lambda: None)


@pytest.fixture(autouse=True)
def _isolate_claude_home_for_plugin_tests(request, tmp_path_factory, monkeypatch):
    """Plugin and marketplace tests must never read the real ~/.claude (plugins or
    settings). Path.home() honors HOME on POSIX and USERPROFILE on Windows.

    The working directory is a tmp dir too: a plugin or marketplace module that
    reloads the registry without the ``plugin_env`` fixture would otherwise scan
    the checkout's own ``<repo>/.claude`` (harmless today, checkout-dependent).

    ``ZIRO_PLUGIN_PREFER_HTTPS=1`` keeps the GitHub clone url on https: the ssh
    probe (``ssh -T git@github.com``) would reach the network, and no plugin test
    may do that."""
    mod = request.node.module.__name__.rsplit(".", 1)[-1]
    if mod.startswith(("test_plugin", "test_marketplace")):
        home = tmp_path_factory.mktemp("cc-home")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.chdir(tmp_path_factory.mktemp("plugin-cwd"))
        monkeypatch.setenv("ZIRO_PLUGIN_PREFER_HTTPS", "1")
    yield


@pytest.fixture(autouse=True)
def _isolate_user_root(monkeypatch, tmp_path_factory):
    """Point ``ZIRO_HOME`` at a per-test tmp dir so nothing a test does lands in
    the developer's real ``~/.ziro``. Seen: every ``init_project`` test recorded
    its pytest tmp dir in the real ``trusted.json`` (450+ stale entries). A test
    that needs a specific home sets its own ``ZIRO_HOME``, which overrides."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path_factory.mktemp("ziro-home")))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))  # F57 homes index
    # F57: the captured ZIRO_SECRETS_KEY, the per-home store caches and the process default
    # store are process state. Tests run as the CLI host does (CliSecretStore); a core test
    # that needs the SDK default sets EnvSecretStore itself.
    import ziro.secrets as secrets_mod
    import ziro.usage as usage_mod
    import ziro_cli.secrets_store as cli_store

    monkeypatch.setattr(cli_store, "_env_key", "")
    monkeypatch.setattr(cli_store, "_passphrase", "")
    monkeypatch.delenv("ZIRO_SECRETS_KEY_SOURCE", raising=False)
    monkeypatch.delenv("ZIRO_SECRETS_PASSPHRASE", raising=False)
    monkeypatch.setattr(cli_store, "_STORES", {})
    monkeypatch.setattr(cli_store, "_SOURCES", {})
    monkeypatch.setattr(cli_store, "_WARNED", set())
    monkeypatch.setattr(cli_store, "_passphrase_asked", False)
    monkeypatch.setattr(cli_store, "_FALLBACKS", {})
    monkeypatch.setattr("ziro.state.env_store._ORIGINS", {})
    monkeypatch.setattr(secrets_mod, "_default", cli_store.CliSecretStore())
    monkeypatch.setattr(usage_mod, "_default", None)
    monkeypatch.setattr(secrets_mod, "_plugin_store", cli_store.KeyringPluginSecrets())
    monkeypatch.delenv("ZIRO_SECRETS_KEY", raising=False)  # a developer's or CI's real key
    monkeypatch.delenv("ZIRO_SECRET_STORES", raising=False)


@pytest.fixture(autouse=True)
def _dummy_llm_credentials(monkeypatch):
    """Building a real adapter (``langchain_openai.ChatOpenAI`` /
    ``langchain_anthropic.ChatAnthropic``) requires an ``api_key`` at construction
    time. Tests that build adapters stub the model catalog and never reach the
    network, so a placeholder key keeps them hermetic on a keyless CI runner (a
    developer's ``.env`` supplies a real one locally, hence green there only)."""
    for _var in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY"):
        if not os.environ.get(_var):
            monkeypatch.setenv(_var, "test-placeholder-key")


@pytest.fixture(autouse=True)
def _reset_active_flavour():
    """flavour-core: a leaked process-global active flavour would corrupt later
    tests in this session (policy overlays, agent filtering, ...). Reset it
    after every test, regardless of how it was set (set_active_flavour directly,
    apply_flavour_choice, an engine build, ...)."""
    yield
    from ziro.core.flavour_runtime import set_active_flavour

    set_active_flavour(None)


@pytest.fixture(autouse=True)
def _reset_active_palette():
    """The active palette is a process global (``theme._ACTIVE``) that several
    tests switch to exercise a live theme change. They each restored it by hand,
    which made "the palette is unchanged" assertions depend on test ORDER — they
    passed only when an earlier test happened to leave the right palette behind.
    Reset to the shipped default after every test so those assertions mean what
    they say, exactly as _reset_active_flavour does for the active flavour."""
    yield
    import ziro_cli.tui.theme as theme_mod

    theme_mod.set_active(theme_mod.BUILTIN_ZIRO)


@pytest.fixture(autouse=True)
def _isolate_custom_providers():
    """Custom labels registered into the process-global ``registry._PROVIDERS``
    (by an earlier test, or at import from the session home) would break tests
    that assert the exact provider set (``available_providers``, the wizard
    snapshot). The file itself follows ``ZIRO_HOME`` (isolated per test above);
    this strips any already-registered custom labels for the duration of the
    test, restoring them after. A test that needs a custom
    provider writes one into its own ``ZIRO_HOME`` and registers into its own
    dict."""
    import ziro.llm.custom as custom
    import ziro.llm.registry as registry

    stripped = {
        k: registry._PROVIDERS.pop(k)
        for k in list(registry._PROVIDERS)
        if k not in custom._BUILTIN_LABELS
    }
    yield
    registry._PROVIDERS.update(stripped)


@pytest.fixture(autouse=True)
def _reset_plugin_registry():
    """F33.1: the plugin registry cache (``discovery._REGISTRY``) is a process
    global. A test that builds it (or any surfacing seam calling ``get_registry()``
    — skills reindex, F33.4 ``merge_plugin_mcp_servers``, …) would otherwise leak
    the machine's real plugins into the test. Pre-seed an EMPTY, already-built
    registry so ``get_registry()`` returns nothing by default (no disk scan); a test
    that needs plugins sets ``_REGISTRY = None`` and calls ``reload_registry`` with
    injected roots. Reset to unbuilt after the test too."""
    import ziro.plugins.discovery as _discovery
    from ziro.plugins.registry import PluginRegistry

    _discovery._REGISTRY = PluginRegistry()
    yield
    _discovery._REGISTRY = None


@pytest.fixture
def no_unc_probe(monkeypatch):
    """Fail if code stats or resolves a UNC path: on Windows that opens an SMB
    session to the named host and can leak the user's NTLM hash. Also treats
    the host as Windows so the refusal is exercised on every OS."""
    import os

    import ziro.fs.tools as fs_tools

    import re

    # Independent of the code under test: \\anything is remote unless it is a
    # device path to a local drive letter (\\?\C:\, \\.\C:\).
    local_device = re.compile(r"^\\\\[?.]\\[A-Za-z]:\\")

    def _guard(real):
        def wrapped(path, *a, **kw):
            s = os.fspath(path) if not isinstance(path, int) else ""
            if isinstance(s, str):
                p = s.replace("/", "\\")
                if p.startswith("\\\\") and not local_device.match(p):
                    raise AssertionError(f"filesystem probe of network path {s!r}")
            return real(path, *a, **kw)
        return wrapped

    monkeypatch.setattr(os, "stat", _guard(os.stat))
    monkeypatch.setattr(os, "lstat", _guard(os.lstat))
    monkeypatch.setattr(os, "readlink", _guard(os.readlink))  # opens SMB like a stat
    monkeypatch.setattr(os.path, "realpath", _guard(os.path.realpath))
    monkeypatch.setattr(fs_tools, "_WINDOWS", True)


@pytest.fixture
def fake_links(monkeypatch):
    """Install an os.readlink for a fixed {path: target} map (real symlinks
    need privilege on Windows)."""
    import os

    def install(links):
        real = os.readlink  # the no_unc_probe-guarded one when that fixture runs first

        def readlink(p, *a, **kw):
            key = os.path.normcase(os.fspath(p))
            for src, dst in links.items():
                if os.path.normcase(str(src)) == key:
                    return dst
            return real(p, *a, **kw)
        monkeypatch.setattr(os, "readlink", readlink)
    return install


@pytest.fixture(autouse=True)
def _no_cancelled_session():
    """A test that ends a session (``proctree.cancel_session``) must not stop the children of the next one."""
    from ziro.core import proctree

    proctree.reset_cancel()
    yield
    proctree.kill_all()
    proctree.reset_cancel()
