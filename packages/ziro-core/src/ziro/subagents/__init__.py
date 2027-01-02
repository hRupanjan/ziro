"""F09 Subagents — context isolation by delegation.

A subagent is a *child agent profile* run behind the ``spawn_subagent`` tool: a
fresh ``build_graph`` invocation on a namespaced thread, with the tools its file
declares (or its parent's when it declares none) that the parent's permissions allow,
bounded by a hard depth limit and a per-thread spawn cap. Only a compact result folds back
into the parent as one ``ToolMessage``.
"""

from ziro.subagents.models import SpawnPolicy, SubagentRunRef, SubagentRunResult

__all__ = ["SpawnPolicy", "SubagentRunRef", "SubagentRunResult"]
