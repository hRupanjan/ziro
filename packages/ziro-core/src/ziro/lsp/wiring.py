"""One reconcile entry point for a session's LSP servers and the ``lsp:*`` tools
(TurnRunner, ChatSession, the plugin hot-load)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ziro.core.trust import trust_revision
from ziro.lsp.config import plugin_lsp_servers
from ziro.plugins.discovery import effective_active_ids

if TYPE_CHECKING:
    from ziro.fs.models import FsConfig
    from ziro.lsp.config import LspServerSpec
    from ziro.lsp.manager import LspManager
    from ziro.spec import PluginConfig
    from ziro.tools.registry import ToolRegistry

NAMESPACE = "lsp"


def _sync_tools(manager: "LspManager", registry: "ToolRegistry") -> None:
    """The tools exist exactly while a trusted, active server owns an extension AND the agent could
    read files itself (they show source lines, so an agent whose file policy is off gets none).
    Present and wanted stays untouched, so a resync mid-turn never makes a tool vanish for an instant."""
    present = NAMESPACE in registry.namespaces()
    # the registry registers ``fs:read_file`` exactly when ``fs.enabled``; a view holds it only if allowed
    can_read = manager.fs_cfg.enabled and any(d.qualified_name == "fs:read_file" for d in registry.all_descriptors())
    if manager.has_servers() and can_read:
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
    specs: "list[LspServerSpec] | None" = None,
) -> "LspManager | None":
    """Reconcile the LSP servers with the thread's trusted, active plugins and (un)register the
    read-only ``lsp:*`` tools to match. Nothing is imported, built or started (no manager, no
    thread) when no plugin declares a usable server; a headless run gets no specs at all.
    ``fs_cfg`` is the session's own file policy (the tools hold every path to it). Never raises: on
    an error the servers stop and the tools go (fail closed), and the manager given is returned. ``specs``
    lets a caller on an event loop compute them off it (discovery walks plugin trees)."""
    try:
        if specs is None:
            specs = plugin_lsp_servers(headless=headless, active_ids=effective_active_ids(thread_id, gate=gate),
                                       workspace=workspace)
        if manager is None:
            if not specs:
                return None
            from ziro.lsp.manager import LspManager

            manager = LspManager(workspace=workspace, fs_cfg=fs_cfg, headless=headless)
        else:
            manager.set_fs_cfg(fs_cfg)
        # asked at every spawn and re-gate, so a thread switch must come back through here; the same
        # inputs again (a switch the TUI resyncs a second time) cost nothing, a trust change is an input
        stamp = (tuple(specs), thread_id, gate, trust_revision())
        if manager.synced_stamp != stamp:
            manager.configure(specs, active_ids=lambda: effective_active_ids(thread_id, gate=gate))
            manager.synced_stamp = stamp
        _sync_tools(manager, registry)
    except Exception as exc:  # noqa: BLE001 - LSP is optional; never break a build
        logger.warning("LSP setup skipped: {}", exc)
        try:
            registry.unregister_namespace(NAMESPACE)
            if manager is not None:
                manager.configure([])
                manager.synced_stamp = None
        except Exception:  # noqa: BLE001
            pass
    return manager
