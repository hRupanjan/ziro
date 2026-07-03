"""F20 — public SDK surface guards.

- ``ziro.__all__`` is pinned (no accidental surface widening);
- ``import ziro`` is torch-free (lazy — the graph stack loads only on use);
- the one-way rule holds: ``app.*`` never imports ``ziro`` (no cycle).

The import-cost / cycle checks run in a subprocess so they observe a clean
``sys.modules``.
"""
from __future__ import annotations

import subprocess
import sys

import ziro


def test_all_is_pinned() -> None:
    assert ziro.__all__ == ["Ziro", "CapabilitiesHandle", "TurnResult", "StreamEvent"]
    for name in ziro.__all__:
        assert getattr(ziro, name) is not None
    assert isinstance(ziro.__version__, str)


def test_dir_exposes_only_public() -> None:
    public = [n for n in dir(ziro) if not n.startswith("_")]
    assert set(public) == set(ziro.__all__)


def test_import_ziro_is_torch_free() -> None:
    code = (
        "import sys, ziro; "
        "assert 'ziro' in sys.modules; "
        "assert 'torch' not in sys.modules, 'import ziro pulled torch'; "
        "assert 'app.cli.runner' not in sys.modules, 'import ziro pulled the graph stack'; "
        "print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout


def test_app_does_not_import_ziro() -> None:
    # Importing a core app module must not drag in the SDK facade (one-way rule).
    code = (
        "import sys; import app.cli.runner; "
        "assert 'ziro' not in sys.modules, 'app.* imported ziro (cycle risk)'; "
        "print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout
