# Ziro from Python

`pip install ziro-core`. An agent made with `create_agent` reads **no** settings file, no flavour, no trust and
no plugins. What you pass is what it has. So nothing in `~/.ziro` can fix or break it, and `ziro config doctor`
does not check it.

```python
from ziro import create_agent
from ziro.permissions.models import PermissionPolicy

agent = create_agent(
    name="reviewer",
    llm="google/gemini-3.5-flash",
    system_prompt="Review the code you are given. Report file, line and problem.",
    tools=["fs:read_file", "fs:grep", "fs:glob_files"],
    permissions=PermissionPolicy(deny=["fs_write:*", "shell:*"]),
)
result = agent.chat("Review src/app.py", user="alice")
print(result.reply)
```

All arguments are keyword arguments.

| Argument | Takes |
| --- | --- |
| `name`, `description`, `user`, `thread` | Names |
| `llm` | A model id (provider from the environment) or an adapter object. Not `provider=` |
| `reasoning_effort` | As in `meta` |
| `system_prompt`, `soul_prompt` | Instructions |
| `tools` | A list of names and tool objects, or `ToolConfig(core=, deferred=, search_k=, max_active=, denylist=)` |
| `permissions` | `PermissionPolicy`, same fields as the section |
| `on_interrupt` | Function that answers approvals. Without it, "ask" means no |
| `guardrails` | `Guardrails(input=, output=, refusal_message=)` with your checkers |
| `memory` | `MemoryConfig`, a LangGraph store, or your own `MemoryProvider` |
| `checkpointer`, `compaction`, `extractor` | Saving, shortening, fact extraction |
| `subagents` | A list of ids or a `SpawnPolicy` |
| `mcp_servers` | A dict, same form as `mcp.servers` |
| `hooks` | `HooksConfig`, or a list of `HookSpec` and `Hook` (a Python function) |
| `plugins` | Off. `True`, a list of ids, or `PluginConfig` |
| `sources`, `skills`, `agents` | Where skills and subagents come from |
| `skill_discovery`, `skill_catalog_limits` | `legacy`, `auto`, `catalog`, `search`, and the limits for `auto` |
| `agents_md`, `context` | Project instructions, your own context |
| `secret_store` | Where keys come from |
| `on_usage` | A function that gets one event per finished model call |
| `spec` | A ready `AgentSpec` with the same fields |

**Your own tool**, and approval for it:

```python
from langchain_core.tools import tool

from ziro import create_agent
from ziro.permissions.models import PermissionPolicy


@tool
def refund(order_id: str) -> str:
    """Refund an order."""
    return f"refunded {order_id}"


agent = create_agent(
    tools=[refund, "subagent:*"],
    subagents=["scout"],
    permissions=PermissionPolicy(ask=["custom:refund"]),
)
```

Your tools are in the namespace `custom`. Subagent tools must be named in `tools`, otherwise the model rarely finds
them. A subagent gets no tool that this agent has to ask for.

**Keys.** By default they come from the environment. A service with several customers passes one store per agent, and
then that store is the only source:

```python
from ziro import create_agent


class CustomerKeys:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def names(self) -> list[str]:
        return sorted(self._values)


def agent_for(values: dict[str, str]):
    return create_agent(llm="google/gemini-3.5-flash", secret_store=CustomerKeys(values))
```

Fill `values` from your password manager at run time, not from the source code.

**Skills and subagents from your own folders.** If you pass `sources`, `skills` or `agents`, that is the whole set. Add
`ZiroDefaults()` to `sources` to include the usual layers.

**Load a file-based agent:** `ziro.profiles.load("coder")` gives an `AgentSpec` for `create_agent(spec=...)`.

Also there: `agent.submit(prompt)` starts a background job, `agent.job(id)` reads it.

To add a source of secrets for the `ziro` command, publish an entry point in the group `ziro.secret_stores`. To add a
source for the encryption key, use `ziro.key_sources`.
