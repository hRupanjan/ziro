"""F09 Subagents — context isolation by delegation.

A subagent is a *child agent profile* run behind the ``spawn_subagent`` tool: a
fresh ``build_graph`` invocation on a namespaced thread, with tool rights
INTERSECTED against the parent's current rights (inherit, never widen), bounded by
a hard depth limit and a per-thread spawn cap. Only a compact result folds back
into the parent as one ``ToolMessage``.
"""

from ziro.subagents.models import SpawnPolicy, SubagentRunRef, SubagentRunResult

__all__ = ["SpawnPolicy", "SubagentRunRef", "SubagentRunResult"]
