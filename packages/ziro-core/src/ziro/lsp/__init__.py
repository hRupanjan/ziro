"""Plugin LSP client (spec 8b, D57): servers declared by trusted, active plugins."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ziro.lsp.manager import LspManager
    from ziro.lsp.tools import make_lsp_tools
    from ziro.lsp.wiring import sync_session_lsp

__all__ = ["LSP_THREAD_NAME", "LspManager", "make_lsp_tools", "sync_session_lsp"]

LSP_THREAD_NAME = "ziro-lsp"  # the manager's loop thread (the REPL routes its log records to a file)


def __getattr__(name: str) -> object:
    # lazy: the manager and the tools pull in the server, the JSON-RPC client and the fs tools, and
    # `ziro.lsp.config` (imported by plugin discovery) must stay cheap
    if name == "LspManager":
        from ziro.lsp.manager import LspManager

        return LspManager
    if name == "make_lsp_tools":
        from ziro.lsp.tools import make_lsp_tools

        return make_lsp_tools
    if name == "sync_session_lsp":
        from ziro.lsp.wiring import sync_session_lsp

        return sync_session_lsp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
