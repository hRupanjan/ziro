"""The namespaces built-in tools register under (no imports, so light modules can use it)."""

# Every namespace a built-in tool registers under, enabled or not: the one list the MCP
# reservation (tools/bootstrap.py), the trust checks (permissions/validate.py) and the hook
# tool names (plugins/tool_map.py) share. tests/test_reserved_namespaces.py checks it
# against every register call in the source.
BUILTIN_NAMESPACES: frozenset[str] = frozenset(
    {"rag", "memory", "tasks", "fs", "fs_write", "handoff", "webfetch", "websearch",
     "clarify", "mode", "shell", "subagent", "lsp", "system"}
)


def is_builtin_namespace(namespace: str) -> bool:
    """A built-in namespace or one under it: a plugin's MCP server is ``<plugin>:<server>``, and
    a plugin named ``fs_write`` would have a ``fs_write:*`` rule match its tools."""
    return namespace.split(":", 1)[0] in BUILTIN_NAMESPACES
