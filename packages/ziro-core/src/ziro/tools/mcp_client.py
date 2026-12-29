"""MCP server connection management and tool ingestion.

Connects to each enabled server declared in mcp_servers.yaml, fetches tool
metadata, applies per-server allowlists, and returns plain LangChain BaseTools.

Design decisions:
- Tool listing is eager (on startup), tool *binding* remains lazy — metadata is
  fetched once so the registry can embed/search it, but MCP tools are never bound
  to the LLM until the model calls load_tools().
- Each MultiServerMCPClient.get_tools() call opens a fresh session and closes it;
  no long-lived connections are held between turns.
- A server that is down logs a warning and is skipped; the rest of the registry
  is unaffected. MCP failures are never fatal.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import subprocess
from collections.abc import Mapping
from loguru import logger
from typing import TYPE_CHECKING, Any, TextIO, Union, cast

from ziro.core.cmdline import split_command

if TYPE_CHECKING:
    from langchain_mcp_adapters.client import MultiServerMCPClient

# Per-invocation timeout for MCP tool calls. MCP tools open a fresh connection on
# every call (no persistent session — see module docstring), so a slow or flaky
# remote server (e.g. a streamable_http endpoint with high latency or a DNS hiccup)
# would otherwise block the whole agent turn indefinitely. A server may override it
# with a `timeout_s` field in mcp_servers.yaml; 0 / negative disables the bound.
DEFAULT_MCP_INVOKE_TIMEOUT_S = 60.0

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.sessions import (
    SSEConnection,
    StdioConnection,
    StreamableHttpConnection,
    WebsocketConnection,
)

_MCPConnection = Union[StdioConnection, SSEConnection, StreamableHttpConnection, WebsocketConnection]

# F18: probe the installed langchain-mcp-adapters once for native `auth` support
# on the HTTP connection TypedDicts. Present in >=0.3 (StreamableHttpConnection.auth:
# httpx.Auth), absent on older pins → we fall back to header injection.
_NATIVE_AUTH_SUPPORT: bool | None = None


def _adapter_supports_native_auth() -> bool:
    """True when the installed adapter exposes ``auth`` on its HTTP connection dicts.

    Cached after the first probe. When present we attach an ``httpx.Auth`` to the
    connection (it refreshes per-request); when absent we inject a static
    ``Authorization`` header instead.
    """
    global _NATIVE_AUTH_SUPPORT
    if _NATIVE_AUTH_SUPPORT is None:
        _NATIVE_AUTH_SUPPORT = "auth" in getattr(
            StreamableHttpConnection, "__annotations__", {}
        )
    return _NATIVE_AUTH_SUPPORT


# Set once _ensure_stdio_errlog has rebound the adapter's stdio_client.
_STDIO_ERRLOG_BOUND = False


def _open_stdio_errlog() -> TextIO:
    """Open a real-fd text sink for stdio MCP servers' stderr.

    Prefers a log file under the workspace logs dir (keeps npx/server stderr noise
    off the TUI and preserves it for debugging); falls back to devnull.
    """
    try:
        from ziro.core.paths import resolve_workspace_data_dir

        log_dir = resolve_workspace_data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        return open(  # noqa: SIM115 — held open for the process lifetime by design
            log_dir / "mcp_stdio.log",
            "a",
            buffering=1,
            encoding="utf-8",
            errors="backslashreplace",
        )
    except Exception:  # noqa: BLE001 — read-only fs etc.: never block the connect
        return open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def _ensure_stdio_errlog() -> None:
    """Bind an explicit ``errlog`` for every stdio server spawn.

    The MCP SDK's ``stdio_client`` defaults ``errlog`` to whatever ``sys.stderr``
    was at *import* time and passes it as the child process's stderr. Under the
    Textual TUI that's Textual's ``_PrintCapture``, whose ``fileno()`` returns -1
    by design — the spawn then dies with ``OSError: [Errno 9] Bad file descriptor``
    before the server ever starts (the "connected, 0 tools" symptom).
    langchain-mcp-adapters exposes no errlog passthrough, so the adapter module's
    imported ``stdio_client`` name is rebound to a partial carrying a real-fd sink.
    Idempotent; the partial always wraps the pristine SDK function, never itself.
    """
    global _STDIO_ERRLOG_BOUND
    if _STDIO_ERRLOG_BOUND:
        return
    from langchain_mcp_adapters import sessions as _adapter_sessions
    from mcp.client.stdio import stdio_client as _sdk_stdio_client

    _adapter_sessions.stdio_client = functools.partial(  # type: ignore[assignment]
        _sdk_stdio_client, errlog=_open_stdio_errlog()
    )
    _STDIO_ERRLOG_BOUND = True


class HeadersHelperError(ValueError):
    """A plugin ``headersHelper`` failed. Messages never carry the helper's output."""


_HELPER_TIMEOUT_S = 10.0
_PLUGIN_DIRS_ENV = "ZIRO_PLUGIN_DIRS"  # = ziro.plugins.inline.ENV_VAR; not imported to keep this module light
_HELPER_MAX_OUTPUT = 1_000_000  # chars of stdout; more fails closed


_USER_SERVER_PREFIXES = ("NPM_CONFIG_", "NVM_", "PNPM_", "BUN_", "UV_")
_USER_SERVER_ALLOW = frozenset({"VIRTUAL_ENV", "NODE_PATH", "PYTHONPATH", "CONDA_PREFIX", "JAVA_HOME", "GOPATH"})


_WARNED_INHERIT: set[str] = set()


def _warn_inherit_env(server: str) -> None:
    if server not in _WARNED_INHERIT:
        _WARNED_INHERIT.add(server)
        logger.warning("MCP server {} runs with inherit_env: true and gets every environment variable, "
                       "keys included; list the ones it needs under secrets: instead", server)


def _child_env(cfg: Mapping[str, object]) -> dict[str, str]:
    """The environment of a stdio MCP server; the server's own ``env`` wins.

    Every server gets the allowlist a hook, an LSP server and a monitor get (OS basics, locale,
    proxy and CA settings): provider keys, tokens and every ``ZIRO_*`` setting stay out (F57 item 8).
    A user-configured server also gets the npm and virtualenv settings ``npx``/``uvx`` need, and the
    secrets its config grants by name (``secrets: [NAME]``). A PLUGIN's server gets only its own
    declared ``env`` (user options expanded) on top."""
    from ziro.hooks.cc import allowed_env

    env = allowed_env()
    if cfg.get("plugin_id") is None and cfg.get("inherit_env") is True:
        # The pre-F57 behaviour, kept as an explicit opt-out for servers not yet moved to grants.
        _warn_inherit_env(str(cfg.get("name") or cfg.get("command") or "?"))
        env = {k: v for k, v in os.environ.items() if k != _PLUGIN_DIRS_ENV}
    elif cfg.get("plugin_id") is None:
        env.update({k: v for k, v in os.environ.items()
                    if k.upper().startswith(_USER_SERVER_PREFIXES) or k.upper() in _USER_SERVER_ALLOW})
        granted = cfg.get("secrets")
        if isinstance(granted, list):
            from ziro.redact import add_names
            from ziro.secrets import get_secret

            add_names(granted)
            for name in granted:
                if isinstance(name, str) and (value := get_secret(name)):
                    env[name] = value
                else:
                    logger.warning("MCP server secret grant {!r} has no value in the secret store", name)
    extra = cfg.get("env")
    if isinstance(extra, Mapping):
        env.update(extra)
    return env


def _helper_env(cfg: Mapping[str, object]) -> dict[str, str]:
    from ziro.hooks.cc import allowed_env

    env = allowed_env()  # the allowlist, not a name denylist: GH_PAT or a DATABASE_URL never reach the helper
    env["CLAUDE_CODE_MCP_SERVER_NAME"] = str(cfg.get("headers_helper_server", ""))
    env["CLAUDE_CODE_MCP_SERVER_URL"] = str(cfg.get("url", ""))
    env["CLAUDE_PLUGIN_ROOT"] = str(cfg.get("headers_helper_cwd", ""))
    return env


async def _run_in_own_group(argv: list[str], cwd: str | None, env: dict[str, str]) -> tuple[int, str]:
    """Run the helper in its OWN process group: ``(exit code, stdout)``. Stdout is read up to the cap
    (the rest is dropped), stderr is dropped. A timeout, a cancelled connect or the end of the session
    kills the whole group, never just the direct child. Raises ``TimeoutError``."""
    from ziro.core.proctree import kill_tree, spawning, track, untrack

    with spawning():
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=os.name != "nt")
        track(proc)

    async def run() -> tuple[int, str]:
        assert proc.stdout is not None
        data = bytearray()
        while chunk := await proc.stdout.read(65536):
            if len(data) <= _HELPER_MAX_OUTPUT:
                data += chunk[: _HELPER_MAX_OUTPUT + 1 - len(data)]
        return await proc.wait(), data.decode("utf-8", errors="replace")

    try:
        return await asyncio.wait_for(run(), _HELPER_TIMEOUT_S)
    finally:  # also on a timeout and on a cancellation
        kill_tree(proc)
        untrack(proc)


async def _run_headers_helper(cfg: Mapping[str, object]) -> dict[str, str]:
    """Run a trusted plugin's ``headersHelper`` and return the headers it prints.

    The caller (discovery) only sets ``headers_helper`` for a trusted plugin. No shell:
    the command is split into an argv list (POSIX) or handed to CreateProcess (Windows).
    stdout and stderr are captured and never logged: they carry secrets.
    """
    cmd = str(cfg["headers_helper"])
    cwd = cfg.get("headers_helper_cwd")
    # Errors are raised after leaving each ``except`` so ``__context__`` stays None: the
    # caught exceptions (TimeoutExpired, UnicodeDecodeError, JSONDecodeError) hold the output.
    err = ""
    result: tuple[int, str] | None = None
    try:
        argv = split_command(cmd)
        if not argv or not argv[0]:
            err = "headersHelper failed to start: empty command"
        else:
            result = await _run_in_own_group(argv, str(cwd) if cwd else None, _helper_env(cfg))
    except TimeoutError:
        err = f"headersHelper timed out after {_HELPER_TIMEOUT_S:g}s"
    except (OSError, ValueError) as exc:
        err = f"headersHelper failed to start: {exc}"
    if result is None:
        raise HeadersHelperError(err)
    code, stdout = result
    if code != 0:
        raise HeadersHelperError(f"headersHelper exited with code {code}")
    out: object = None
    bad = len(stdout) > _HELPER_MAX_OUTPUT
    if not bad:
        try:
            out = json.loads(stdout)
        except ValueError:
            bad = True
    if bad:
        raise HeadersHelperError("headersHelper output is not valid JSON")
    if not isinstance(out, dict) or not all(isinstance(v, str) for v in out.values()):
        raise HeadersHelperError("headersHelper must print a JSON object of string values")
    return {str(k): v for k, v in out.items()}


def _verify_bundle_at_spawn(bundle: Mapping[str, object]) -> None:
    """Re-verify a bundled server's extraction right before the spawn.

    The MCP config is resolved long before the process starts, so the tree the
    config names could be replaced in between. The archive is re-hashed and the
    tree is compared with it again here, at the launch seam: a tree that does
    not match the consented archive is refused (a ``ValueError``, so the server
    is skipped instead of running unknown bytes).
    """
    from ziro.plugins.bundles import verify_at_spawn

    verify_at_spawn(bundle)


async def _build_connection(cfg: dict[str, Any]) -> _MCPConnection:
    """Convert one mcp_servers.yaml server entry to a langchain-mcp-adapters connection dict.

    Async because an OAuth-protected server may need to acquire a token (cache hit,
    refresh, or a one-time interactive/device-code flow) before the connection dict
    can be built. A plugin server's ``headers_helper`` (trusted plugins only) is run
    on every build, so a reconnect gets fresh headers; its headers override static ones.
    """
    transport = cfg.get("transport", "stdio")
    conn: _MCPConnection
    if transport == "stdio":
        _ensure_stdio_errlog()  # real-fd stderr sink; see the function docstring
        bundle = cfg.get("ziro_bundle")
        if isinstance(bundle, Mapping):
            # a bundled server: the extraction is verified again here, at the
            # seam that spawns the process
            await asyncio.to_thread(_verify_bundle_at_spawn, bundle)  # a full re-hash: off the graph loop
        # The allowlist (PATH, npm config, APPDATA, ...) plus granted secrets, not the SDK's
        # get_default_environment(), which strips too much on Windows; see _child_env.
        env = _child_env(cfg)
        stdio: StdioConnection = {
            "transport": "stdio",
            "command": cfg["command"],
            "args": cfg.get("args", []),
            "env": env,
        }
        cwd = cfg.get("cwd")
        if cwd:
            # a bundled server runs in its own extraction dir
            stdio["cwd"] = str(cwd)
        conn = stdio
    elif transport == "sse":
        sse: SSEConnection = {"transport": "sse", "url": cfg["url"]}
        if "headers" in cfg:
            sse["headers"] = dict(cfg["headers"])
        conn = sse
    elif transport == "streamable_http":
        http: StreamableHttpConnection = {"transport": "streamable_http", "url": cfg["url"]}
        if "headers" in cfg:
            http["headers"] = dict(cfg["headers"])
        conn = http
    elif transport == "websocket":
        # F18: wire the already-imported WebsocketConnection TypedDict.
        ws: WebsocketConnection = {"transport": "websocket", "url": cfg["url"]}
        conn = ws
    else:
        raise ValueError(f"Unknown MCP transport: {transport!r}")

    helper_auth = False
    if str(cfg.get("headers_helper") or "").strip() and transport in ("sse", "streamable_http"):
        extra = await _run_headers_helper(cfg)
        conn_h = cast(dict[str, Any], conn)
        conn_h["headers"] = {**(conn_h.get("headers") or {}), **extra}
        helper_auth = any(k.lower() == "authorization" for k in extra)

    # --- F18 OAuth overlay (sse / streamable_http only) ----------------------
    auth = cfg.get("auth")
    if isinstance(auth, dict) and auth.get("type") == "oauth" and not helper_auth:
        if transport not in ("sse", "streamable_http"):
            raise ValueError(
                f"OAuth is only supported on sse/streamable_http, not {transport!r}"
            )
        from ziro.tools.mcp_models import OAuthConfig
        from ziro.tools.oauth import BearerAuth, OAuthBroker

        server_name = cfg.get("__server_name__", cfg.get("url", "mcp"))
        broker = OAuthBroker(server_name, OAuthConfig(**auth))
        token = await broker.get_access_token()  # cache hit / refresh / interactive flow
        conn_d = cast(dict[str, Any], conn)
        if _adapter_supports_native_auth():
            # httpx.Auth → reads the broker's *current* token per request, so a
            # mid-session refresh applies without rebuilding the connection.
            conn_d["auth"] = BearerAuth(broker)
        else:
            headers = dict(conn_d.get("headers") or {})
            headers["Authorization"] = f"Bearer {token}"
            conn_d["headers"] = headers
    return conn


async def _fetch_one(client: "MultiServerMCPClient", server_name: str) -> list[BaseTool]:
    """Fetch tools from one server. Returns [] on any error so failures are non-fatal."""
    try:
        tools: list[BaseTool] = await client.get_tools(server_name=server_name)
        logger.info("MCP '{}': fetched {} tool(s)", server_name, len(tools))
        return tools
    except asyncio.CancelledError:
        raise  # never swallow cancellation — a wait_for timeout must actually fire
    except BaseException as exc:
        # Unwrap ExceptionGroup / BaseExceptionGroup so the real cause is visible.
        inner = exc
        while hasattr(inner, "exceptions") and inner.exceptions:  # type: ignore[union-attr]
            inner = inner.exceptions[0]  # type: ignore[union-attr]
        if inner is exc:
            logger.warning("MCP '{}' unavailable, skipping. Reason: {}", server_name, exc)
        else:
            logger.warning(
                "MCP '{}' unavailable, skipping. Reason: {} (inner: {})",
                server_name,
                exc,
                inner,
            )
        return []


def _server_timeout(cfg: dict[str, Any]) -> float:
    """Resolve a server's per-call timeout (seconds). Missing → default; invalid → default."""
    raw = cfg.get("timeout_s", DEFAULT_MCP_INVOKE_TIMEOUT_S)
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.warning("MCP: invalid timeout_s {!r}, using default {}s", raw, DEFAULT_MCP_INVOKE_TIMEOUT_S)
        return DEFAULT_MCP_INVOKE_TIMEOUT_S


def _wrap_timeout(tool: BaseTool, timeout_s: float) -> BaseTool:
    """Bound an MCP tool's async invocation so a slow/unreachable remote server
    can't freeze the agent turn.

    On timeout the wrapper raises ``TimeoutError``; ``dynamic_tool_node`` catches it
    and folds it into an error ``ToolMessage`` so the turn continues instead of
    hanging. ``timeout_s <= 0`` (or a tool with no async path) is left untouched.
    """
    orig = getattr(tool, "coroutine", None)
    if timeout_s <= 0 or orig is None:
        return tool

    @functools.wraps(orig)
    async def _bounded(*args: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.wait_for(orig(*args, **kwargs), timeout=timeout_s)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise TimeoutError(
                f"MCP tool '{tool.name}' timed out after {timeout_s:.0f}s "
                "(remote server slow or unreachable)."
            ) from exc

    tool.coroutine = _bounded  # type: ignore[attr-defined]
    return tool


def _apply_allowlist(tools: list[BaseTool], allowlist: list[str] | None) -> list[BaseTool]:
    if not allowlist:
        return tools
    allowed = set(allowlist)
    filtered = [t for t in tools if t.name in allowed]
    missing = allowed - {t.name for t in filtered}
    if missing:
        logger.warning("Allowlist names not found in server response: {}", missing)
    return filtered


async def build_mcp_tools(
    mcp_config: dict[str, Any] | None = None,
) -> dict[str, list[BaseTool]]:
    """Connect to all enabled MCP servers and return {server_name: [BaseTool]}.

    Args:
        mcp_config: Parsed mcp_servers.yaml dict. If None, loads from disk.

    Returns:
        Mapping from server name to the (allowlist-filtered) list of its BaseTools.
        Servers that fail to connect are omitted from the result (non-fatal).
    """
    if mcp_config is None:
        from ziro.core.config import load_mcp_config
        from ziro.tools.mcp_models import server_dicts

        mcp_config = {"servers": server_dicts(load_mcp_config().servers)}

    servers_cfg: dict[str, dict[str, Any]] = mcp_config.get("servers", {})
    enabled = {
        name: cfg
        for name, cfg in servers_cfg.items()
        if cfg.get("enabled", True) is not False
    }
    if not enabled:
        return {}

    from langchain_mcp_adapters.client import MultiServerMCPClient

    connections: dict[str, _MCPConnection] = {}
    for name, cfg in enabled.items():
        try:
            connections[name] = await _build_connection({**cfg, "__server_name__": name})
        except (KeyError, ValueError) as exc:
            logger.warning("MCP '%s': invalid config, skipping. %s", name, exc)

    if not connections:
        return {}

    client = MultiServerMCPClient(connections)

    # Fetch all servers concurrently; individual failures are caught inside _fetch_one.
    tasks = [_fetch_one(client, name) for name in connections]
    fetched: list[list[BaseTool]] = await asyncio.gather(*tasks)

    result: dict[str, list[BaseTool]] = {}
    for server_name, tools in zip(connections, fetched):
        cfg = enabled[server_name]
        allowlist: list[str] | None = cfg.get("allowlist") or None
        filtered = _apply_allowlist(tools, allowlist)
        timeout_s = _server_timeout(cfg)
        result[server_name] = [_wrap_timeout(t, timeout_s) for t in filtered]

    return result
