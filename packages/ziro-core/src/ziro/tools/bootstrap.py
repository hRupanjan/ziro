"""Registry bootstrap — wire local tools + MCP tools into one ToolRegistry.

Usage pattern (in main.py):

    registry = build_local_registry(store)
    mcp_tools = await build_mcp_tools()    # tools/mcp_client.py
    ingest_mcp_tools(registry, mcp_tools)
    graph = build_graph(llm, store, checkpointer, registry=registry)

build_graph() also calls this automatically when no registry is passed,
producing a local-only registry (useful for tests and offline runs).
"""

from __future__ import annotations

import functools

from langchain_core.tools import BaseTool
from langgraph.store.base import BaseStore

from ziro.core.config import (
    load_clarify_config,
    load_fs_config,
    load_handoff_config,
    load_modes_config,
    load_shell_config,
    load_system_info_config,
    load_webfetch_config,
    load_websearch_config,
)
from ziro.core.trust import one_trust_pass
from ziro.tools.namespaces import is_builtin_namespace, reserved_namespace_fix
from ziro.tools.registry import ToolRegistry


def register_optional_tool(registry: ToolRegistry, profile, namespace: str) -> None:
    """Register a policy-gated optional tool into a live registry iff its policy is
    enabled. Single source of truth for the bootstrap conditional AND the F21
    capability ``on_enable`` hook. Idempotent: re-registering a present namespace
    is a no-op."""
    if namespace in registry.namespaces():
        return
    if namespace == "webfetch":
        wcfg = profile.load_webfetch_config() if profile else load_webfetch_config()
        if wcfg.enabled:
            from ziro.webfetch.tool import make_webfetch_tools

            for t in make_webfetch_tools(wcfg):
                registry.register(t, "webfetch")
    elif namespace == "websearch":
        scfg = profile.load_websearch_config() if profile else load_websearch_config()
        if scfg.enabled:
            from ziro.websearch.tool import make_websearch_tools

            for t in make_websearch_tools(scfg):
                registry.register(t, "websearch")
    elif namespace == "shell":
        scfg = profile.load_shell_config() if profile else load_shell_config()
        if scfg.enabled:
            from ziro.tools.shell import make_shell_tool

            for t in make_shell_tool(scfg):
                registry.register(t, "shell")
    elif namespace == "fs_write":
        fcfg = profile.load_fs_config() if profile else load_fs_config()
        if fcfg.enabled and fcfg.allow_write:
            from ziro.fs.tools import make_fs_write_tools

            for t in make_fs_write_tools(fcfg):
                registry.register(t, "fs_write")


@one_trust_pass()
def build_local_registry(store: BaseStore, profile=None) -> ToolRegistry:
    """Create a ToolRegistry populated with all local (non-MCP) tools.

    ``profile`` (optional ``AgentProfile``) selects per-agent config; without it
    the project-root config files / library defaults are used.
    """
    from ziro.handoff.tools import make_handoff_tools
    from ziro.memory.models import MemoryConfig
    from ziro.memory.tools import make_memory_tools
    from ziro.memory.ziro_provider import ZiroMemoryProvider, memory_provider_for
    from ziro.rag.retriever import make_rag_tools
    from ziro.tasks.tools import make_todo_tools

    registry = ToolRegistry()
    for t in make_rag_tools():
        registry.register(t, "rag")
    # Non-legacy skill discovery (4.1/4.2): load_skill is core alongside
    # search_skills / load_skill_ref. A legacy registry stays identical.
    if profile is not None and getattr(profile, "skill_discovery", "legacy") != "legacy":
        from ziro.rag.retriever import make_load_skill_tool

        registry.register(make_load_skill_tool(), "rag")
    # Memory tools register only when memory is enabled (C3 decision 6); the
    # provider is the profile's host provider when it has one, else the default
    # store-backed provider.
    mem_cfg = profile.load_memory_config() if profile is not None else MemoryConfig()
    if mem_cfg.enabled:
        provider = (
            memory_provider_for(profile, store)
            if profile is not None
            else ZiroMemoryProvider(store, mem_cfg)
        )
        for t in make_memory_tools(provider, mem_cfg, profile):
            registry.register(t, "memory")
    for t in make_todo_tools():
        registry.register(t, "tasks")
    # read_file / grep / glob_files: cross-platform local file tools under "fs".
    # On by default (FsConfig.enabled), path-confined to the project root.
    fcfg = profile.load_fs_config() if profile is not None else load_fs_config()
    if fcfg.enabled:
        from ziro.fs.tools import make_fs_tools

        for t in make_fs_tools(
            fcfg, profile.load_attachment_config() if profile is not None else None
        ):
            registry.register(t, "fs")
        # F27: mutating file tools under a SEPARATE "fs_write" namespace so the F06
        # permission gate can `ask` (HITL) on writes while reads stay `allow`.
        if fcfg.allow_write:
            from ziro.fs.tools import make_fs_write_tools

            for t in make_fs_write_tools(fcfg):
                registry.register(t, "fs_write")
    # F07 Human Handoff: register request_handoff under "handoff", gated by the
    # per-agent handoff_policy.yaml `enabled` flag (off → tool unregistered).
    hcfg = profile.load_handoff_config() if profile is not None else load_handoff_config()
    if hcfg.enabled:
        for t in make_handoff_tools(hcfg):
            registry.register(t, "handoff")
    # F-webfetch: register web_fetch under "webfetch" (deferred tool), gated by the
    # per-agent webfetch_policy.yaml `enabled` flag. Single source of truth for the
    # gate + the F21 capability on_enable hook (register_optional_tool).
    register_optional_tool(registry, profile, "webfetch")
    # Native web_search: register web_search under "websearch" (deferred tool),
    # gated by websearch_policy.yaml `enabled` (default on). Replaces the Tavily MCP.
    register_optional_tool(registry, profile, "websearch")
    # ask_user_question: register under "clarify" (core tool), gated by the
    # per-agent clarify_policy.yaml `enabled` flag (off → tool unregistered).
    ccfg = profile.load_clarify_config() if profile is not None else load_clarify_config()
    if ccfg.enabled:
        from ziro.clarify.tools import make_clarify_tools

        for t in make_clarify_tools(ccfg):
            registry.register(t, "clarify")
    # Modes: exit_plan_mode registered ONLY when modes are enabled AND the agent
    # has a plan-gate mode (ModesConfig.has_plan_gate()) — an agent with no
    # plan-gate mode never sees this tool at all (mirrors the clarify/handoff
    # enabled-flag gates above). The explicit ``enabled`` check is defense in
    # depth: resolve_spec() already returns passthrough when disabled, so a
    # disabled config with a stray plan_gate mode entry shouldn't register the
    # tool either.
    modes_cfg = profile.load_modes_config() if profile is not None else load_modes_config()
    if modes_cfg.enabled and modes_cfg.has_plan_gate():
        from ziro.modes.tools import make_mode_tools

        for t in make_mode_tools(modes_cfg):
            registry.register(t, "mode")
    # F10 Shell: registered ONLY when the agent's policy enables it. Off by default,
    # so the tool is not even discoverable. Qualified name "shell:run_shell" (F06
    # default-deny key). Single source of truth (register_optional_tool) shared with
    # the F21 capability on_enable hook.
    scfg = profile.load_shell_config() if profile is not None else load_shell_config()
    register_optional_tool(registry, profile, "shell")
    if scfg.enabled:
        from loguru import logger

        logger.warning(
            "run_shell REGISTERED for agent '{}' (mode={}). Ensure permissions.yaml "
            "allow+ask gates shell:run_shell.",
            getattr(profile, "agent_id", "?"),
            scfg.mode,
        )
    # F54 system_info: read-only host facts under "system" (core tool), gated by
    # system_info_policy.yaml `enabled`. Placed after scfg so it reports the same shell.
    sicfg = profile.load_system_info_config() if profile is not None else load_system_info_config()
    if sicfg.enabled:
        from ziro.tools.system_info import make_system_info_tools

        for t in make_system_info_tools(sicfg, scfg):
            registry.register(t, "system")
    # Monorepo phase 3 (create_agent): a SpecProfile carries consumer-supplied
    # BaseTool objects; register them under their declared namespaces. Plain
    # AgentProfiles don't have the hook — duck-typed, zero cost for YAML agents.
    extra = getattr(profile, "extra_tool_entries", None)
    if callable(extra):
        for tool_obj, namespace in extra():
            registry.register(tool_obj, namespace)
    return registry


def register_subagent_tools(registry: ToolRegistry, spawn_ctx, profile=None) -> None:
    """Register the F09 subagent tools under the ``subagent`` namespace.

    Called in a *second* pass after the registry + parent graph exist (the
    bootstrap chicken-and-egg: ``spawn_subagent`` needs the registry it lives in).
    A no-op when the parent's ``subagent_policy.yaml`` has ``enabled: false``, so
    callers that don't want subagents (tests, indexer CLI) get them simply absent.
    """
    from ziro.core.config import load_subagent_policy
    from ziro.subagents.tool import make_subagent_tools

    policy = profile.load_subagent_policy() if profile is not None else load_subagent_policy()
    if not policy.enabled:
        return
    for t in make_subagent_tools(spawn_ctx, policy):
        registry.register(t, "subagent")


@functools.cache
def _reserved_tool_names() -> frozenset[str]:
    """Built-in tools bound by bare name outside the registry (F44 structured result, the
    discovery meta tools): an MCP tool of the same name would collide with or replace one."""
    from ziro.subagents.structured import SUBMIT_RESULT  # lazy: jsonschema costs ~90 ms
    from ziro.tools.meta_tools import make_meta_tools

    return frozenset({SUBMIT_RESULT, *(t.name for t in make_meta_tools(ToolRegistry()))})


def _from_plugin(server_name: str) -> bool:
    """True for ``<plugin>:<server>`` of an installed plugin: a user's own server may hold a colon too."""
    head, colon, _ = server_name.partition(":")
    if not colon:
        return False
    from ziro.plugins.discovery import plugin_namespaces

    try:
        return head in plugin_namespaces().values()
    except Exception:  # noqa: BLE001 - a broken plugin tree never breaks MCP setup
        return False


def _reserved_namespace(registry: ToolRegistry, server_name: str) -> bool:
    # Built-in namespaces are trusted-local (permissions/validate.py, plugins/tool_map.py), so an
    # MCP server under one would dodge the untrusted-content checks, shadow built-in tools and
    # delete them on disconnect.
    # A namespace already holding local tools (``create_agent`` tools) is reserved too, and so is
    # a plugin server under one (``fs:x``), whose tools an ``fs:*`` rule would match.
    head = server_name.split(":", 1)[0]
    if not is_builtin_namespace(server_name) and not any(
        d.namespace in (server_name, head) and d.source == "local" for d in registry.all_descriptors()
    ):
        return False
    from loguru import logger

    logger.warning("MCP server '{}' skipped: the '{}' tool namespace is reserved for built-in tools; {}",
                   server_name, head, reserved_namespace_fix(server_name, plugin=_from_plugin(server_name)))
    return True


def _allowed_tools(server_name: str, tools: list[BaseTool]) -> list[BaseTool]:
    reserved = _reserved_tool_names()
    refused = [t.name for t in tools if t.name in reserved]
    if not refused:
        return tools
    from loguru import logger

    logger.warning("MCP server '{}': tool(s) {} skipped, the name is reserved for a built-in tool",
                   server_name, ", ".join(refused))
    return [t for t in tools if t.name not in reserved]


def ingest_mcp_tools(
    registry: ToolRegistry,
    mcp_tools_by_server: dict[str, list[BaseTool]],
) -> None:
    """Register MCP tools into an existing registry under their server namespaces.

    Skips servers with empty tool lists (already handled by mcp_client).
    """
    for server_name, tools in mcp_tools_by_server.items():
        if _reserved_namespace(registry, server_name):
            continue
        tools = _allowed_tools(server_name, tools)
        for tool in tools:
            registry.register(tool, namespace=server_name, source="mcp")
        if tools:
            from loguru import logger
            logger.info(
                "Registered {} MCP tool(s) from server '{}'", len(tools), server_name
            )


def reingest_mcp_server(
    registry: ToolRegistry,
    server_name: str,
    tools: list[BaseTool],
) -> tuple[int, int]:
    """Replace a single MCP server's tools in the registry, idempotently (F18).

    Unregisters every tool currently under ``server_name`` then registers the
    freshly fetched ``tools`` under the same namespace with ``source="mcp"``.
    Re-runnable: calling twice with the same tools yields the same registry state
    (no duplicates). Pass ``tools=[]`` to disconnect (pure removal).

    Returns (removed_count, added_count).
    """
    if _reserved_namespace(registry, server_name):
        return 0, 0
    tools = _allowed_tools(server_name, tools)
    removed = registry.unregister_namespace(server_name)
    for tool in tools:
        registry.register(tool, namespace=server_name, source="mcp")
    if tools:
        from loguru import logger

        logger.info(
            "Re-ingested {} MCP tool(s) for server '{}' (removed {} stale)",
            len(tools),
            server_name,
            len(removed),
        )
    return len(removed), len(tools)
