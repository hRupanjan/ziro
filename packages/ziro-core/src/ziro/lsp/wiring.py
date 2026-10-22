"""One reconcile entry point for a session's LSP servers and the ``lsp:*`` tools
(TurnRunner, ChatSession, the plugin hot-load)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ziro.lsp.config import plugin_lsp_servers
from ziro.plugins.discovery import effective_active_ids

if TYPE_CHECKING:
    from ziro.fs.models import FsConfig
    from ziro.lsp.manager import LspManager
    from ziro.spec import PluginConfig
    from ziro.tools.registry import ToolRegistry

NAMESPACE = "lsp"


def _sync_tools(manager: "LspManager", registry: "ToolRegistry") -> None:
    """The tools exist exactly while a trusted, active server owns an extension. Present and wanted
    stays untouched, so a resync mid-turn never makes a tool vanish for an instant."""
    present = NAMESPACE in registry.namespaces()
    if manager.has_servers():
        if not present:
            from ziro.lsp.tools import make_lsp_tools

            for tool in make_lsp_tools(manager):
                registry.register(tool, NAMESPACE)
    elif present:
        registry.unregister_namespace(NAMESPACE)


def sync_session_lsp(
    manager: "LspManager | None",
    registry: "ToolRegistry",
    *,
    thread_id: str | None,
    gate: "PluginConfig | None",
    headless: bool,
    workspace: Path,
    fs_cfg: "FsConfig",
) -> "LspManager | None":
    """Reconcile the LSP servers with the thread's trusted, active plugins and (un)register the
    read-only ``lsp:*`` tools to match. Nothing is imported, built or started (no manager, no
    thread) when no plugin declares a usable server; a headless run gets no specs at all.
    ``fs_cfg`` is the session's own file policy (the tools hold every path to it). Never raises: on
    an error the servers stop and the tools go (fail closed), and the manager given is returned."""
    try:
        specs = plugin_lsp_servers(headless=headless, active_ids=effective_active_ids(thread_id, gate=gate),
                                   workspace=workspace)
        if manager is None:
            if not specs:
                return None
            from ziro.lsp.manager import LspManager

            manager = LspManager(workspace=workspace, fs_cfg=fs_cfg, headless=headless)
        else:
            manager.set_fs_cfg(fs_cfg)
        # asked at every spawn and re-gate, so a thread switch must come back through here
        manager.configure(specs, active_ids=lambda: effective_active_ids(thread_id, gate=gate))
        _sync_tools(manager, registry)
    except Exception as exc:  # noqa: BLE001 - LSP is optional; never break a build
        logger.warning("LSP setup skipped: {}", exc)
        try:
            registry.unregister_namespace(NAMESPACE)
            if manager is not None:
                manager.configure([])
        except Exception:  # noqa: BLE001
            pass
    return manager
