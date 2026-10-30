"""F20 — public SDK surface guards.

- ``ziro.__all__`` is pinned (no accidental surface widening);
- ``import ziro`` is torch-free (lazy — the graph stack loads only on use);
- ``ziro_cli.*`` may pull in the lazy ``ziro`` package (the HF-bootstrap probe
  imports it as a side effect, see ``ziro_cli/__init__.py``), but must never
  drag in the heavy SDK facade
  (``ziro.agent`` / ``TurnRunner``), which would double-build the engine.

The import-cost / cycle checks run in a subprocess so they observe a clean
``sys.modules``.
"""
from __future__ import annotations

import subprocess
import sys

import ziro


def test_all_is_pinned() -> None:
    assert ziro.__all__ == [
        "Ziro", "CapabilitiesHandle", "TurnResult", "StreamEvent",
        "create_agent", "Agent", "AgentSpec", "ToolConfig", "Guardrails",
        "PluginConfig", "fork_thread",
    ]
    for name in ziro.__all__:
        assert getattr(ziro, name) is not None
    assert isinstance(ziro.__version__, str)


def test_sdk_exports_fork_thread() -> None:
    import ziro.state.fork

    assert ziro.fork_thread is ziro.state.fork.fork_thread


def test_dir_exposes_only_public() -> None:
    public = [n for n in dir(ziro) if not n.startswith("_")]
    assert set(public) == set(ziro.__all__)


def test_import_ziro_is_torch_free() -> None:
    code = (
        "import sys, ziro; "
        "assert 'ziro' in sys.modules; "
        "assert 'torch' not in sys.modules, 'import ziro pulled torch'; "
        "assert 'ziro.runtime.runner' not in sys.modules, 'import ziro pulled the graph stack'; "
        "print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout


def test_app_does_not_import_ziro_agent() -> None:
    # Importing a core app module may pull in the lazy top-level ``ziro`` package
    # (the alias finder + HF-bootstrap probe in ziro_cli/__init__.py import it as a
    # side effect since Task 2 of the monorepo restructure), but must not drag in
    # the heavy SDK facade (ziro.agent / TurnRunner) — that would double-build
    # the engine.
    code = (
        "import sys; import ziro.runtime.runner; "
        "assert 'ziro.agent' not in sys.modules, "
        "'ziro_cli.* imported the ziro SDK facade (cycle risk)'; "
        "print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout
