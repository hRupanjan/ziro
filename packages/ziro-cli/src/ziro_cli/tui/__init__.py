"""Ziro Textual TUI front-end (F12).

A thin, long-lived front-end over :class:`ziro.runtime.runner.TurnRunner`: read input
→ ``run_turn`` with an async approval-modal renderer + an event sink → paint the
transcript, side pane (todos + active tools), and status footer.

The public surface is two launchers:

- :func:`run_app` — ``async def run_app(runner) -> None``. The contract
  ``ziro_cli/main.py`` depends on: it ASSUMES ``runner.session()`` is *already* entered
  by the caller (so ``runner.graph`` is built) and simply drives the Textual app.
- :func:`run_tui` — a synchronous convenience that wraps :func:`run_app`.

Textual is imported lazily *inside* these functions so that
``from ziro_cli.tui import run_app`` never fails at import time even if Textual is
absent — ``main.py`` catches :class:`ImportError` raised when the launcher is
actually called and degrades to the plain ``rich`` REPL.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ziro.runtime.runner import TurnRunner

__all__ = ["run_app", "run_tui"]


async def run_app(runner: "TurnRunner") -> None:
    """Drive the Textual TUI to completion over an already-open ``runner.session()``.

    Raises :class:`ImportError` (cleanly) if Textual cannot be imported, so the
    caller can degrade.
    """
    from ziro_cli.tui.app import ZiroTUI

    await ZiroTUI(runner).run_async()


def run_tui(runner: "TurnRunner") -> None:
    """Synchronous convenience launcher around :func:`run_app`'s app.

    NOTE: like :func:`run_app`, this assumes ``runner.session()`` is already
    entered by the caller. Raises :class:`ImportError` if Textual is absent.
    """
    from ziro_cli.tui.app import ZiroTUI

    ZiroTUI(runner).run()
