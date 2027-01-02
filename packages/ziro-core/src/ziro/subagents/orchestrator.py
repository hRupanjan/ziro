"""Subagent orchestration — build (cached), isolate, run, persist (F09).

A subagent is a child agent profile run behind the ``spawn_subagent`` tool. The
orchestrator drives a *plain* ``build_graph`` output imperatively via ``ainvoke``
(the tool node is already async), so the parent graph topology is unchanged.

Safety rails (all enforced here, before any compile/LLM where possible):

  * **Depth limit** — ``config["subagent_depth"] >= policy.max_depth`` → ``depth_blocked``;
    the child config carries ``depth + 1`` so grandchildren are bounded.
  * **Spawn cap** — ``len(state["subagent_runs"]) >= policy.max_spawns_per_thread`` → ``cap``.
  * **Allow/deny** — denylist + (optional) allowlist + disabled child profile → ``denied``.
  * **Tool resolution** — a child gets the tools its file declares, or its parent's
    *current* ones when it declares none, minus its disallowed tools; never one the
    parent is denied, and never a write/shell tool the parent would have to ask for.
  * **Recursion bound** — the child graph runs with ``recursion_limit`` so a stuck
    child surfaces as ``recursion`` instead of hanging.
  * **Thread namespacing** — child runs on ``f"{parent_thread}::sub::{agent_id}::{n}-{uuid12}"``,
    with a fresh per-attempt suffix (``::m{i}``) when the orchestrator fails over
    across candidate models (see ``run_subagent``).

Provider/model: a child runs on the session's ACTIVE provider
(``config["provider"]``, falling back to ``get_default_provider()``) and walks
an ordered candidate list resolved by ``resolve_subagent_run_config`` — the
subagent's own ``.agent.md`` pin, else the parent's ``subagent_policy.yaml``
``model_defaults`` table, else a ``${EXECUTION_MODEL}`` tier fallback — failing
over to the next candidate on any non-recursion, non-interrupt exception.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections import OrderedDict
from collections.abc import Collection, Iterable, Mapping, Sequence
import dataclasses
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Literal, TypedDict, cast

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphBubbleUp, GraphRecursionError
from langgraph.types import Command
from loguru import logger

from ziro.core.trust import one_trust_pass
from ziro.core.agent_profiles import AgentProfile, get_subagent_profile, list_subagent_profiles
from ziro.plugins.text import printable_ascii
from ziro.graph.graph import build_graph, build_hook_runner
from ziro.graph.state import collect_turn_reply, extract_text, is_synthetic_human
from ziro.graph.time_budget import child_window
from ziro.memory.models import MemoryConfig
from ziro.memory.write_scopes import ALL_KINDS, child_write_kinds, kinds_from
from ziro.subagents.ceiling import SpawnCeiling, default_spawn_ceiling
from ziro.subagents.leases import LeaseLost
from ziro.subagents.models import SpawnPolicy, SubagentModelDefault, SubagentRunResult
from ziro.subagents.structured import FALLBACK_SUFFIX, SUBMIT_INSTRUCTION, accepted_result, schema_problem

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.graph.state import CompiledStateGraph
    from ziro.graph.approvals import ApprovalQueue
    from ziro.subagents.records import SpawnRecordStore

    from ziro.core.agent_models import ToolPolicy
    from langgraph.store.base import BaseStore

    from ziro.hooks import HookRunner
    from ziro.hooks.models import Hook
    from ziro.spec import PluginConfig
    from ziro.memory.provider import ScopeKind
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener
    from ziro.tools.registry import ToolRegistry
    from ziro.sources import ProfileLike, SkillLibrary, SubagentLibrary
    from ziro.subagents.routes import Route


MAX_SUBAGENT_STOP_CONTINUATIONS = 10  # each child ainvoke gets a fresh step budget, so a Stop hook is bounded here


class WaitClock:
    """Elapsed run time excluding this run's and its descendants' approval waits."""

    def __init__(self, parent: "WaitClock | None" = None) -> None:
        self.parent = parent
        self.loop = asyncio.get_running_loop()
        self.started_at = time.monotonic()
        self.changed = asyncio.Event()
        self.waited = 0.0
        self.open_waits = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def open(self) -> None:
        self._change(1)

    def close(self) -> None:
        self._change(-1)

    def _change(self, delta: int) -> None:
        with self._lock:
            was_open = self.open_waits > 0
            self.open_waits = max(0, self.open_waits + delta)
            if not was_open and self.open_waits:
                self._opened_at = time.monotonic()
            elif was_open and not self.open_waits and self._opened_at is not None:
                self.waited += time.monotonic() - self._opened_at
                self._opened_at = None
        try:
            self.loop.call_soon_threadsafe(self.changed.set)
        except RuntimeError:
            pass  # the loop has closed; still propagate this wait to the ancestors
        if self.parent is not None:
            self.parent._change(delta)

    def running(self, now: float) -> float:
        with self._lock:
            waited = self.waited + (now - self._opened_at if self._opened_at is not None else 0.0)
        return max(0.0, now - self.started_at - waited)


@dataclass
class SpawnContext:
    """Shared deps the orchestrator needs to build & run a child graph.

    Late-bound: populated after the registry + parent graph exist (see
    ``bootstrap.register_subagent_tools`` / ``main.py``). The ``store`` and
    ``checkpointer`` are the SAME backend instances the parent uses (Sqlite/FAISS in
    Dev, Postgres/PGVector in Prod); only ``thread_id`` differs per child.
    """

    llm: object
    store: "BaseStore"
    checkpointer: object
    registry: "ToolRegistry"
    parent_core: list[str] = field(default_factory=list)
    runner: "HookRunner | None" = None  # F30: optional HookRunner for subagent_stop
    # Phase 2 completion push: (run_id, agent_id, status) → None. Fired by a
    # detached bg subagent's done-callback. None ⇒ poll-only (Phase 1).
    on_subagent_done: Callable[[str, str, str], None] | None = None
    subagents: "SubagentLibrary | None" = None
    skills: "SkillLibrary | None" = None
    # Memory write ceiling (C3): the scope kinds THIS run may write. A child's
    # ceiling is threaded into its config ("memory_write_kinds") and never
    # widens the parent's, mirroring the permission intersection.
    memory_write_kinds: "frozenset[ScopeKind]" = frozenset(ALL_KINDS)
    # Spawn permission ceiling (5.3): the parent's permission policy + mode
    # overlay, applied at spawn so a HITL-gated parent never yields a shell- or
    # write-capable child. Built where the parent graph is built; the default is
    # fail-closed (library PermissionPolicy, no mode overlay).
    ceiling: SpawnCeiling = field(default_factory=default_spawn_ceiling)
    # F57: the parent agent's host-supplied secret store; a child reads its keys from it too.
    secret_store: "SecretStore | None" = None
    on_usage: "UsageListener | None" = None


# Process-lifetime cache: compiling a child graph per spawn is the dominant cost
# risk (the XL concern). Keyed by (agent_id, permission_fingerprint, provider, model)
# so repeat spawns under identical rights + provider/model are free, while distinct
# rights or a different failover candidate compile distinctly. The key also holds
# the project's trust state, which decides the project files a compile reads.
_GRAPH_CACHE: OrderedDict[
    tuple[str, str, str | None, str, str | None, int, str, bool, str, str, str, bool, int, int, int, int],
    tuple[object, "SubagentLibrary | None", "SecretStore | None", "UsageListener | None"],
] = OrderedDict()
_GRAPH_CACHE_MAX = 64


def reset_subagent_cache() -> None:
    """Dev hook: clear the compiled-graph cache (e.g. after editing a child config)."""
    _GRAPH_CACHE.clear()


def _project_trust_key() -> str:
    """The project's config hash while it is trusted, else "": a revoke, or a
    re-trust of edited files, never reuses a child compiled under the old answer
    (``build_graph`` reads the trusted-only project files such as permissions)."""
    from ziro.core import trust
    from ziro.core.paths import find_project_root

    root = find_project_root()
    return trust.trusted_hash(root) if root is not None else ""


def _parent_active_ids(parent_configurable: dict) -> set[str]:
    """The PARENT thread's active plugin-id set, best-effort (never raises). Threaded
    into the child config so a subagent inherits its parent's activation — the
    child's own namespaced ``::sub::`` thread is never indexed, so the resolver
    couldn't otherwise recover it."""
    from ziro.plugins.discovery import active_ids_from_configurable

    try:
        return active_ids_from_configurable(parent_configurable)
    except Exception:  # noqa: BLE001
        return set()


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, default=str).encode("utf-8")).hexdigest()[:16]


def _fingerprint(rights: set[str]) -> str:
    """Order-insensitive, stable hash of the restricted rights set (cache key)."""
    joined = "|".join(sorted(rights))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Tool resolution: declared tools, else the parent's; the parent's verdict gates both
# ---------------------------------------------------------------------------

def _named_tools(registry: "ToolRegistry", names: list[str]) -> set[str]:
    """``names`` with namespace tokens expanded. Unlike ``expand`` alone, a concrete name adds no companions:
    a tool nobody named would be reported as withheld."""
    return {q for n in names for q in ([n] if ":" in n and not n.endswith(":*") else registry.expand([n]))}


def resolve_parent_rights(
    state: dict,
    config: "RunnableConfig",
    *,
    parent_core: list[str] | None = None,
    registry: "ToolRegistry | None" = None,
) -> set[str]:
    """The tools the parent holds *now*: what a child that declares none inherits.

    Its profile core tools (``parent_core``, namespace tokens expanded as its own graph
    does), its active deferred tools (``state["active_tools"]``), and any thread-granted
    permissions (``state["tool_permissions"]``). When the parent is itself a child, its
    resolved tools (``child_tools``) replace ``parent_core``, which is the root agent's.
    """
    own = (config.get("configurable") or {}).get("child_tools")
    core = list(own if own is not None else parent_core or [])
    rights = _named_tools(registry, core) if registry is not None else set(core)
    rights.update(state.get("active_tools", []) or [])
    rights.update(state.get("tool_permissions", []) or [])
    return rights


def declared_not_held(registry: "ToolRegistry", child_profile: "ProfileLike", parent_rights: set[str]) -> frozenset[str]:
    """Registered tools the child's file declares and the parent does not hold; the spawn ceiling judges each.

    Only for a file the user vouches for: a plugin agent and a file of an untrusted project stay within
    what the parent holds."""
    if (getattr(child_profile, "plugin_owner", None) or getattr(child_profile, "untrusted_project", False)
            or getattr(child_profile, "inherit_tools", False)):
        return frozenset()
    declared = registry.expand(list(child_profile.load_tool_policy().core_tools))
    return frozenset(declared) & {d.qualified_name for d in registry.all_descriptors()} - parent_rights


# A child raises permission prompts only (as in Claude Code): it never asks the user, hands off to a human, or
# leaves plan mode (a child never runs in one; resolve_spec gives it no mode). F59 may route a plan to the parent.
CHILD_NEVER_TOOLS = frozenset({"clarify:ask_user_question", "handoff:request_handoff", "mode:exit_plan_mode"})


def resolve_child_allowed(
    registry: "ToolRegistry",
    child_policy: "ToolPolicy",
    parent_rights: set[str],
    *,
    inherit: bool = False,
    exclude: Iterable[str] = (),
) -> set[str]:
    """Intersection of the child profile's tool policy and the rights the spawn allows.

    The child's declared core tools are its *requested* surface; ``parent_rights`` is the
    ceiling: what the parent holds, plus the declared tools its permissions allow
    (``declared_not_held``). The result is what the child may bind / discover / load.
    Namespace tokens (``rag`` / ``rag:*``)
    in the child's policy are expanded against the full registry first.

    A child whose result lacks ``fs:read_file`` loses every ``lsp:*`` tool (they read source on its behalf).

    ``inherit`` means the request IS the parent's rights (a file with no ``tools:``);
    it is still the ceiling, never more. ``exclude`` is subtracted
    after expansion, so ``shell:run_shell`` also drops its read/kill companions.
    """
    if inherit:
        allowed = set(parent_rights)
    else:
        child_requested = set(registry.expand(list(child_policy.core_tools)))
        allowed = {q for q in child_requested if q in parent_rights}
    allowed -= CHILD_NEVER_TOOLS
    banned = list(exclude)
    if banned:
        allowed -= set(registry.expand(banned))
    if "fs:read_file" not in allowed:
        # the `lsp:*` tools answer with source lines: a child that cannot read files itself gets none
        allowed = {q for q in allowed if not q.startswith("lsp:")}
    return allowed


# ---------------------------------------------------------------------------
# Cached child-graph build (reuses build_graph verbatim)
# ---------------------------------------------------------------------------

@one_trust_pass()
def get_child_graph(
    agent_id: str,
    parent_rights: set[str],
    *,
    store: "BaseStore",
    checkpointer,
    registry: "ToolRegistry",
    provider: str | None,
    model: str,
    reasoning_effort: str | None = None,
    subagents: "SubagentLibrary | None" = None,
    headless: bool = True,
    agent_shell: bool = False,
    trusted: bool | None = None,
    code_hooks: Sequence["Hook"] = (),
    plugin_gate: "PluginConfig | None" = None,
    active_ids: frozenset[str] | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
):
    """An already-compiled child graph (cached) for ``agent_id`` under
    ``parent_rights``, built on the ACTIVE ``provider`` + a specific ``model``
    (the orchestrator walks the candidate list and rebuilds per model on failover).
    Reuses the SINGLE ``build_graph`` entry point. Cache key includes
    provider+model+reasoning_effort — two runs on the same model but a
    different resolved effort must not share a cached binding. The key also holds
    the child's resolved ``allowed`` set and the project's trust state, so a trust
    grant or revoke (plugin or project) never reuses a compile built under the other answer. ``trusted`` (optional) is a precomputed ``plugin_trusted()`` verdict. ``headless`` defaults to True (fail
    closed): a plugin agent in an unattended run gets no tools. ``agent_shell`` (D94)
    lifts the child's own shell default-deny, only for a trusted plugin agent when not headless.
    ``code_hooks``, ``plugin_gate`` and ``active_ids`` are the root's (8.2): the child's hook runner folds them
    in, and the key holds them, with the file's own hooks and ``headless``, so no two runs share a runner that
    would behave differently."""
    from ziro.compaction.window import resolve_output_budget
    from ziro.core.config import get_llm
    from ziro.llm.registry import credentials_generation

    profile = _child_profile(agent_id, subagents)
    if trusted is not None and isinstance(profile, AgentProfile):
        profile._trusted = trusted  # the verdict the caller computed off the event loop
    plugin_trusted = getattr(profile, "plugin_trusted", None)
    agent_shell = bool(
        agent_shell and not headless and getattr(profile, "plugin_owner", None) is not None
        and plugin_trusted is not None and plugin_trusted()
    )
    if agent_shell:
        verdict = cast(AgentProfile, profile)._trusted
        profile = dataclasses.replace(cast(AgentProfile, profile), agent_shell=True)
        profile._trusted = verdict  # replace() drops the init=False verdict; keep the one that gated agent_shell
    if headless and getattr(profile, "plugin_owner", None) is not None:
        allowed: set[str] = set()
    else:
        allowed = resolve_child_allowed(
            registry, profile.load_tool_policy(), parent_rights,
            inherit=bool(getattr(profile, "inherit_tools", False)),
            exclude=getattr(profile, "disallowed_tools", ()),
        )
    fp = _fingerprint(parent_rights) + _fingerprint(allowed)
    token = subagents.token if subagents is not None else 0
    version = subagents.version() if subagents is not None else ""
    child_hooks = getattr(profile, "child_hooks", None)
    key = (agent_id, fp, provider, model, reasoning_effort, token, version, agent_shell, _project_trust_key(),
           _digest(child_hooks.model_dump_json() if child_hooks is not None else ""),
           _digest(repr(plugin_gate), sorted(active_ids) if active_ids is not None else None), headless,
           id(code_hooks), id(secret_store), id(on_usage),  # two tenants' stores never share a compiled child
           credentials_generation())  # stays last: a graph built on an old key or address is dropped below
    if key in _GRAPH_CACHE:
        _GRAPH_CACHE.move_to_end(key)
        return _GRAPH_CACHE[key][0]
    for cached_key in list(_GRAPH_CACHE):
        if cached_key[-1] != key[-1] or (
                cached_key[0] == agent_id and cached_key[5] == token and cached_key[6] != version):
            del _GRAPH_CACHE[cached_key]
    if key not in _GRAPH_CACHE:
        child_registry = registry.view(allowed)
        max_out = resolve_output_budget(model, profile.load_compaction_config(), provider)
        child_llm = get_llm(
            model, max_tokens=max_out,
            reasoning_effort=reasoning_effort,
            provider=provider, retry_cfg=profile.load_retry_config(), secret_store=secret_store, on_usage=on_usage,
        )
        runner = build_hook_runner(
            profile, headless=headless, top_level=False, child_hooks=child_hooks, plugin_gate=plugin_gate,
            code_hooks=code_hooks, active_ids=active_ids)
        graph = build_graph(
            child_llm, store, checkpointer, registry=child_registry, profile=profile,
            model=model, provider=provider, register_interrupt_runner=False, hook_runner=runner,
            secret_store=secret_store,
            on_usage=on_usage,
        )
        _GRAPH_CACHE[key] = (graph, subagents, secret_store, on_usage)  # keep ids live while cached
        while len(_GRAPH_CACHE) > _GRAPH_CACHE_MAX:
            _GRAPH_CACHE.popitem(last=False)
    return _GRAPH_CACHE[key][0]


def _child_profile(agent_id: str, subagents: "SubagentLibrary | None") -> "ProfileLike":
    return subagents.profile(agent_id) if subagents is not None else get_subagent_profile(agent_id)


def _child_memory_config(child_profile: "ProfileLike") -> MemoryConfig:
    """The child's own ``MemoryConfig`` when its profile exposes the loader (YAML
    and SDK profiles do), else library defaults (test doubles)."""
    load = getattr(child_profile, "load_memory_config", None)
    return load() if callable(load) else MemoryConfig()


def _spawnable_profiles(subagents: "SubagentLibrary | None") -> list["ProfileLike"]:
    if subagents is not None:
        return subagents.profiles(include_disabled=False)
    return cast(list["ProfileLike"], list_subagent_profiles())


def _child_skill_library(
    parent_configurable: Mapping[str, object],
    spawn_ctx: SpawnContext,
    child_profile: "ProfileLike",
) -> "SkillLibrary":
    from ziro.sources.skills import SkillLibrary, default_skill_library

    child_library = getattr(child_profile, "skill_library", None)
    default_library = default_skill_library()
    if isinstance(child_library, SkillLibrary) and child_library is not default_library:
        return child_library
    parent_library = parent_configurable.get("skill_library")
    if not isinstance(parent_library, SkillLibrary):
        parent_library = spawn_ctx.skills
    if not isinstance(parent_library, SkillLibrary):
        parent_library = default_library
    child_skills = list(getattr(child_profile, "skills", []) or [])
    return parent_library.scoped(child_skills) if child_skills else parent_library


def _own_plugin_skill(child_profile: "ProfileLike", skill_id: str, max_bytes: int) -> str | None:
    """``skill_id``'s SKILL.md from the agent's OWN plugin tree, so a same-named user,
    project or other-plugin skill in the merged library cannot stand in for it."""
    from ziro.sources.base import safe_id

    base = getattr(child_profile, "plugin_dir", None)
    if base is None or not safe_id(skill_id):
        return None
    try:
        path = (base / "skills" / skill_id / "SKILL.md").resolve()
        if not path.is_file() or not path.is_relative_to(base.resolve()):
            return None
        return path.read_bytes()[:max_bytes].decode("utf-8", errors="replace")
    except (OSError, ValueError, RuntimeError):
        return None


def _preloaded_task(task: str, child_profile: "ProfileLike", library: "SkillLibrary") -> str:
    """The child's first message: its preloaded skills (plugin agent ``skills:``), one
    ``Skill '<id>':`` block each, then the task. The agent's own plugin's skill wins over
    the merged library's; a skill neither has is skipped."""
    names = tuple(getattr(child_profile, "preload_skills", ()) or ())
    if not names:
        return task
    from ziro.core.agent_md import parse_agent_md_text

    blocks: list[str] = []
    for name in names:
        skill_id = name.rsplit(":", 1)[-1]
        try:
            text = _own_plugin_skill(child_profile, skill_id, library.max_file_bytes) or library.read(skill_id, "SKILL.md")
        except Exception as exc:  # noqa: BLE001 - a missing or bad skill must not fail the spawn
            logger.info("preload skill {} skipped: {}", skill_id, type(exc).__name__)
            continue
        _, body = parse_agent_md_text(text)
        blocks.append(f"Skill '{skill_id}':\n{body.strip()}")
    return "\n\n".join([*blocks, task])


# ---------------------------------------------------------------------------
# Allow / deny gating
# ---------------------------------------------------------------------------

def _is_allowed_child(agent_id: str, policy: SpawnPolicy, subagents: "SubagentLibrary | None" = None) -> bool:
    if agent_id in policy.denylist:
        return False
    if policy.allowed_children and agent_id not in policy.allowed_children:
        return False
    # Disabled child profiles (or unknown ids) are rejected.
    try:
        profile = _child_profile(agent_id, subagents)
    except Exception:
        return False
    return bool(getattr(profile, "enabled", True))


# ---------------------------------------------------------------------------
# Handoff extraction + transcript persistence
# ---------------------------------------------------------------------------

def _extract_handoff(messages: list) -> tuple[str, list[str]]:
    """Parse the trailing ``HANDOFF:`` block if present; else all of the child's
    assistant text. Reading only the last message dropped real results: a child
    often writes its answer alongside a tool call, then closes with a thin line
    like "The summary above covers ...", and the parent got only that line (the
    same bug collect_turn_reply fixes for the main chat). Never returns empty
    (resilience over a strict-JSON contract)."""
    text = collect_turn_reply(messages).strip() if messages else ""
    if "HANDOFF:" in text:
        summary = text.rsplit("HANDOFF:", 1)[1].strip()
        if summary:
            return summary, []
    if text:
        return text, []
    return "(subagent returned no textual answer)", []


def _persist_transcript(store, parent_thread: str, run_id: str, agent_id: str, messages: list) -> None:
    """Persist the child's full transcript under ("subagent_runs", parent_thread).

    Parent state holds only short refs, so checkpoints stay small. Best-effort —
    a store failure must not fail the spawn (the summary already returned)."""
    try:
        rendered = []
        for m in messages:
            if is_synthetic_human(m):
                continue
            role = getattr(m, "type", "?")
            line = f"[{role}] {extract_text(getattr(m, 'content', ''))}"
            fallback = (getattr(m, "response_metadata", None) or {}).get("ziro_fallback")
            if fallback is not None:
                # agent_node substituted a canned reply; say why the model gave none.
                line += f" [model fallback: {fallback or 'empty response'}]"
            rendered.append(line)
        from ziro.core.paths import data_identity

        store.put(
            ("subagent_runs", parent_thread),
            run_id,
            # data_dir: the store is per user, threads per workspace; a thread delete drops only its own runs
            {"agent_id": agent_id, "run_id": run_id, "transcript": "\n".join(rendered),
             "data_dir": data_identity()},
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("subagent transcript persist failed for {}: {}", run_id, exc)


def load_transcript(
    store, config: "RunnableConfig", run_id: str, max_chars: int, known: Collection[str] = (),
) -> str:
    """Pull a past child run's full transcript by run_id (capped). Keyed by the
    parent thread, so a child can only read transcripts under its own parent or,
    for a session fork, the threads it was forked from, and only the runs in
    ``known`` (its ``subagent_runs`` ledger, copied at the fork point)."""
    from ziro.state.threads_index import fork_ancestors

    tid: str = config["configurable"]["thread_id"]
    item = None
    # a session fork's copied refs live under the threads it was forked from (F44), read-only;
    # only ledger run ids: the source's later runs stay private even when their id leaks
    for owner in [tid, *(fork_ancestors(tid) if run_id in known else [])]:
        try:
            item = store.get(("subagent_runs", owner), run_id)
        except Exception:
            item = None
        if item is not None:
            break
    if item is None:
        return f"No transcript found for run_id '{run_id}'."
    text = str((item.value or {}).get("transcript", ""))
    if len(text) > max_chars:
        return text[:max_chars] + f"\n…(truncated at {max_chars} chars)"
    return text


# ---------------------------------------------------------------------------
# Model + reasoning-effort resolution (policy table, not a CSV failover list)
# ---------------------------------------------------------------------------

class _RouteKw(TypedDict, total=False):
    route: Route
    effort: str
    response_format: dict[str, object]


class _Shown(TypedDict):
    route: str | None
    effort: str | None
    chosen_by: Literal["parent", "default"]


# (agent_id, model) pairs already warned about a literal model id (once per process).
_LITERAL_WARNED: set[tuple[str, str]] = set()


def _warn_literal(agent_id: str, models: Iterable[str]) -> None:
    from ziro.llm.model_tiers import TIER_TOKENS

    for model in models:
        if model in TIER_TOKENS or (agent_id, model) in _LITERAL_WARNED:
            continue
        _LITERAL_WARNED.add((agent_id, model))
        logger.warning(
            "subagent {}: literal model id {!r} is deprecated; map a tier in models.yaml instead",
            agent_id, model,
        )


def resolve_subagent_run_config(
    agent_id: str, provider: str, profile, policy: SpawnPolicy,
    *, model: str | None = None, effort: str | None = None,
) -> tuple[list[str], str | None]:
    """Ordered model candidates (tier tokens resolved) + reasoning effort for
    spawning ``agent_id`` under ``provider``.

    Precedence, independently for model and reasoning_effort:
      0. A parent's validated route ``model`` / ``effort``, if given: the
         model the route check saw, never re-resolved from its tier.
      1. The subagent's own ``.agent.md`` frontmatter field, if set (model ->
         wrapped as a 1-item list).
      2. ``policy.model_defaults[agent_id][provider]``.
      3. ``policy.model_defaults["default"][provider]``.
      4. Tier fallback: ``[resolve_tier_model("execution", provider)]`` for
         model, ``None`` (-> the OPENROUTER_REASONING_EFFORT env default
         inside get_llm) for reasoning_effort.
    """
    from ziro.llm.model_tiers import resolve_model_token, resolve_tier_model

    def _entry(key: str) -> SubagentModelDefault | None:
        return (policy.model_defaults.get(key) or {}).get(provider)

    entry = _entry(agent_id) or _entry("default")

    if model is not None:
        candidates = [model]
    elif profile.model:
        _warn_literal(agent_id, [profile.model])
        candidates = [resolve_model_token(profile.model, provider) or profile.model]
    elif entry and entry.model:
        _warn_literal(agent_id, entry.model)
        candidates = [resolve_model_token(m, provider) or m for m in entry.model]
    else:
        candidates = [resolve_tier_model("execution", provider)]

    reasoning_effort = effort if effort is not None else getattr(profile, "reasoning_effort", None)
    if reasoning_effort is None and entry is not None:
        reasoning_effort = entry.reasoning_effort

    return candidates, reasoning_effort


# ---------------------------------------------------------------------------
# Durable runs (F45 phase 2): one spawn record per child, fenced by this process's lease
# ---------------------------------------------------------------------------

# run_id -> the task driving that child in this process (the first run, or recovery). A spawn call that
# runs again attaches to it instead of starting a second child.
_RUN_FUTURES: dict[str, "asyncio.Future[SubagentRunResult]"] = {}


def _records(spawn_ctx: "SpawnContext | None") -> "SpawnRecordStore | None":
    return getattr(getattr(spawn_ctx, "checkpointer", None), "spawn_records", None)


def _track(run_id: str, task: "asyncio.Future[SubagentRunResult]") -> None:
    """Register ``task`` as ``run_id``'s driver until it ends."""
    _RUN_FUTURES[run_id] = task

    def _forget(done: "asyncio.Future[SubagentRunResult]") -> None:
        if _RUN_FUTURES.get(run_id) is done:
            del _RUN_FUTURES[run_id]

    task.add_done_callback(_forget)


class SpawnCall(TypedDict):
    """The spawn call a child belongs to: its AI message, the call's place in it, the task's index, and
    whether the child detached. Rides in ``configurable["_spawn_call"]``; the tools set it."""

    ai: str
    pos: int
    index: int
    background: bool


def spawn_run_id(parent_thread: str, agent_id: str, used: int, call: SpawnCall) -> str:
    """The same run id every time the call runs (the ledger count alone repeats; the call's token does not)."""
    token = hashlib.sha256(f"{call['ai']}|{call['pos']}|{call['index']}".encode()).hexdigest()[:12]
    return f"{parent_thread}::sub::{agent_id}::{used + 1}-{token}"


async def _find_run(records: "SpawnRecordStore", parent_thread: str, call: SpawnCall) -> dict[str, object] | None:
    try:
        return await records.find_by_call(parent_thread, call["ai"], call["pos"], call["index"])
    except Exception as exc:  # noqa: BLE001 - a broken store means a first run, not a failed spawn
        logger.warning("spawn record lookup failed: {}", type(exc).__name__)
        return None


async def _reattach(
    record: dict[str, object], *, spawn_ctx: "SpawnContext", policy: SpawnPolicy, config: "RunnableConfig",
) -> SubagentRunResult:
    """A spawn call that already has a child: its saved result, the run this process drives, or (when no
    process drives it and its lease is free) a recovery of it here."""
    run_id, agent_id = str(record["run_id"]), str(record["agent_id"])
    if record["status"] != "running" and record.get("result") is not None:
        return SubagentRunResult.model_validate(record["result"])
    driver = _RUN_FUTURES.get(run_id)
    if driver is not None and not driver.done():
        try:
            return await asyncio.shield(driver)
        except asyncio.CancelledError:
            if driver.cancelled():  # the child was killed, not this call
                return SubagentRunResult(run_id=run_id, agent_id=agent_id, status="error", summary="Cancelled.")
            raise
    records = cast("SpawnRecordStore", _records(spawn_ctx))
    if not await _take(records, record):
        return SubagentRunResult(
            run_id=run_id, agent_id=agent_id, status="error",
            summary="Another process is running this child, so it was not started again.", error="owned elsewhere",
        )
    task = asyncio.ensure_future(_run_recovered(record, spawn_ctx=spawn_ctx, policy=policy, config=config, ask=None))
    _track(run_id, task)
    return await asyncio.shield(task)


async def _take(records: "SpawnRecordStore", record: dict[str, object]) -> bool:
    """Take the child's lease: only when it expired or its owner is provably dead."""
    from ziro.subagents.leases import OwnerId, keeper_for

    previous: OwnerId | None = None
    try:
        previous = OwnerId.decode(str(record["owner"])) if record.get("owner") else None
    except (TypeError, ValueError):
        pass
    return await asyncio.to_thread(keeper_for(records).try_take, str(record["run_id"]), previous)


def _record_fields(
    call: SpawnCall, *, run_id: str, cfg: Mapping[str, object], parent_thread: str, agent_id: str, task: str,
    depth: int, attempt: int, model: str, provider: str, route: "Route | None", effort: str | None,
    fmt: dict[str, object] | None, child_config: "RunnableConfig", ceiling_rights: set[str], session_id: str | None,
) -> dict[str, object]:
    from ziro.core.paths import data_identity

    conf = cast("dict[str, object]", child_config["configurable"])
    return {
        "data_dir": data_identity(), "user_id": str(cfg.get("user_id", "default")),
        "session_id": session_id, "root_thread": str(cfg.get("root_thread", parent_thread)),
        "parent_thread": parent_thread, "parent_ai_message_id": call["ai"], "parent_position": call["pos"],
        "task_index": call["index"], "parent_agent_id": cfg.get("agent_id"), "agent_id": agent_id, "task": task,
        "depth": depth, "attempt": attempt, "model": model, "provider": provider,
        "route": {"instance": route.instance, "tier": route.tier, "model": route.model} if route is not None else None,
        "effort": effort, "response_format": fmt,
        # the route is its own column (rebuilt with its capabilities); live objects are dropped by the store;
        # a monotonic time window means nothing to another process, so a recovered child uses the run clock
        "configurable": {k: v for k, v in conf.items() if k not in ("route", "time_window")},
        "ceiling_rights": sorted(ceiling_rights), "background": call["background"], "continuation_step": 0,
    }


class _Durable:
    """One child run's spawn record. A store that fails costs the durability, never the run."""

    def __init__(self, records: "SpawnRecordStore", run_id: str) -> None:
        from ziro.subagents.leases import keeper_for

        self.records, self.run_id = records, run_id
        self.keeper = keeper_for(records)
        self.owner = self.keeper.owner_key

    def owns(self) -> bool:
        """Whether this process still holds the child's lease: the tool node asks before each call."""
        return self.keeper.owns(self.run_id)

    async def start(self, fields: Mapping[str, object]) -> bool:
        """Write the record (running, leased) before the child starts, and keep its lease.

        False when either failed: a child nothing recorded or fenced must not run, since a crash or a
        takeover would then find nothing to reattach to or to stop."""
        from ziro.subagents.leases import LEASE_SECONDS

        try:
            await self.records.put({**fields, "run_id": self.run_id, "status": "running", "owner": self.owner,
                                    "lease_until": time.time() + LEASE_SECONDS})
            return await asyncio.to_thread(self.keeper.hold, self.run_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("spawn record for {} not written: {}", self.run_id, type(exc).__name__)
            return False

    async def step(self, value: int) -> None:
        try:
            await self.records.set_continuation(self.run_id, self.owner, value)
        except Exception as exc:  # noqa: BLE001
            logger.warning("continuation step for {} not saved: {}", self.run_id, type(exc).__name__)

    async def finish(self, result: SubagentRunResult) -> bool:
        """Save the result; False only when another process took the lease (this one must stop)."""
        try:
            return await self.records.set_result(
                self.run_id, self.owner, "done" if result.status == "completed" else "error", result.model_dump())
        except Exception as exc:  # noqa: BLE001
            logger.warning("spawn result for {} not saved: {}", self.run_id, type(exc).__name__)
            return True
        finally:
            self.keeper.release(self.run_id)


def _lost(run_id: str, agent_id: str) -> SubagentRunResult:
    return SubagentRunResult(
        run_id=run_id, agent_id=agent_id, status="error",
        summary="Another process took over this child, so this one stopped.", error="lease lost",
    )


@dataclass
class _Drive:
    """What a child's drive loop saw, for the failover and result rules."""

    waited: bool = False
    raw_actions: set[str] = field(default_factory=set)


async def _invoke_child(
    graph, config: "RunnableConfig", first_input: object, *, agent_id: str, run_id: str, depth: int,
    child_ask, durability: Literal["sync"] | None, checkpointer: object, drive: _Drive,
):
    """Run the child's graph and answer its raw interrupts until it finishes (the one copy for a first
    run and a recovered one)."""
    final = await graph.ainvoke(first_input, config, durability=durability)
    while isinstance(final, dict) and final.get("__interrupt__"):
        from ziro.graph.approvals import label_request
        from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value

        intr = final["__interrupt__"][0]
        req = InterruptRequest.model_validate(intr.value)
        labelled = label_request(req, agent_id, run_id, depth)
        if checkpointer is None:
            drive.raw_actions.add("deny")
            break
        if child_ask is not None:
            drive.waited = True
            response = await asyncio.wrap_future(child_ask.push(req))
        else:
            response = InterruptResponse(action="deny", source="policy")
            drive.raw_actions.add(response.action)
        final = await graph.ainvoke(
            Command(resume={intr.id: resume_value(labelled, response)}), config, durability=durability,
        )
    return final


async def _state_of(graph, config: "RunnableConfig") -> tuple[int, bool]:
    """The child thread's checkpoint ``step`` and whether it holds any messages (False when unreadable)."""
    try:
        snapshot = await graph.aget_state(config)
        return int((snapshot.metadata or {}).get("step", 0)), bool((snapshot.values or {}).get("messages"))
    except Exception:  # noqa: BLE001
        return 0, False


def _file_stop_runner(profile: "ProfileLike") -> "HookRunner | None":
    """A runner of only this child's own file ``Stop`` hooks (they are ``subagent_stop`` specs), or None."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HookEvent, HooksConfig

    file_hooks = getattr(profile, "child_hooks", None)
    specs = [h for h in file_hooks.hooks if h.event is HookEvent.subagent_stop] if file_hooks is not None else []
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs))) if specs else None


async def _stop_continuations(
    messages: list, *, spawn_ctx: SpawnContext, config: "RunnableConfig", state: dict, agent_id: str, run_id: str,
    graph, child_config: "RunnableConfig", durability: Literal["sync"] | None, durable: _Durable | None,
    file_stop: "HookRunner | None" = None,
) -> list:
    """Let a ``SubagentStop`` hook send the child back to work; each continuation notes its start step. The
    session's hooks run first, then the child file's own ``Stop`` hooks (``file_stop``), scoped to this child."""
    runners = [r for r in (spawn_ctx.runner, file_stop) if r is not None]
    if not runners:
        return messages
    from ziro.graph.nodes import _stop_continue_message

    for round_no in range(MAX_SUBAGENT_STOP_CONTINUATIONS + 1):
        stop = None
        try:
            from ziro.hooks.models import HookEvent, hook_context

            for runner in runners:  # arun: off the loop, killed on a user abort
                stop = await runner.arun(HookEvent.subagent_stop, hook_context(
                    HookEvent.subagent_stop, config, state=state, tool_name=agent_id,
                    tool_result={"run_id": run_id, "status": "completed"},
                    event_data={"agent_id": run_id, "agent_type": agent_id, "stop_hook_active": round_no > 0}))
                for note in stop.notices:
                    logger.info("SubagentStop hook notice: {}", printable_ascii(note))
                if stop.verb == "deny":
                    break
        except Exception:  # noqa: BLE001 - a hook must never break a subagent run
            break
        if stop is None or stop.verb != "deny" or round_no >= MAX_SUBAGENT_STOP_CONTINUATIONS:
            break
        if durable is not None:  # a restart gives the child what is left of THIS continuation (6.4)
            await durable.step((await _state_of(graph, child_config))[0])
        try:  # the same child graph and config: the child continues its own thread
            final = await graph.ainvoke(
                {"messages": [_stop_continue_message(stop.reason, stop.context_text, "SubagentStop")]}, child_config,
                durability=durability)
        except GraphBubbleUp:
            raise
        except Exception as exc:  # noqa: BLE001 - the reply the child already gave stands
            logger.warning("subagent run {} stop continuation failed: {}", run_id, type(exc).__name__)
            break
        messages = final.get("messages", []) if isinstance(final, dict) else messages
    return messages


def _completed_result(
    messages: list, *, spawn_ctx: SpawnContext, parent_thread: str, run_id: str, agent_id: str,
    fmt: dict[str, object] | None, child_ask, drive: _Drive, reported: list[str], model: str, shown: "_Shown",
) -> SubagentRunResult:
    summary, artifacts = _extract_handoff(messages)
    if child_ask is not None:
        summary += child_ask.automatic_note
    if drive.raw_actions:
        summary += "\n" + "\n".join(
            f"[An approval request from this subagent was answered automatically with '{action}'; "
            "no one was asked.]"
            for action in sorted(drive.raw_actions)
        )
    structured = accepted_result(messages) if fmt is not None else None
    if fmt is not None and structured is None:
        summary = f"{summary}\n{FALLBACK_SUFFIX}"
    _persist_transcript(spawn_ctx.store, parent_thread, run_id, agent_id, messages)
    return SubagentRunResult(
        run_id=run_id, agent_id=agent_id, status="completed",
        summary=summary, artifacts=artifacts, withheld=reported,
        model=model, structured=structured, **shown,
    )


# ---------------------------------------------------------------------------
# The core: run a single child
# ---------------------------------------------------------------------------

async def run_subagent(
    agent_id: str,
    task: str,
    *,
    state: dict,
    config: "RunnableConfig",
    spawn_ctx: SpawnContext,
    policy: SpawnPolicy,
    route: "Route | None" = None,
    effort: str | None = None,
    response_format: dict[str, object] | None = None,
) -> SubagentRunResult:
    cfg = config["configurable"]
    depth = cfg.get("subagent_depth", 0)
    parent_thread = cfg["thread_id"]
    spawns_used = len(state.get("subagent_runs", []) or [])

    # --- gating (cheap, before any compile/LLM) ---
    if not policy.enabled or depth >= policy.max_depth:
        return SubagentRunResult(
            run_id="-", agent_id=agent_id, status="depth_blocked",
            summary="Subagent dispatch not permitted at this depth.",
        )
    if not _is_allowed_child(agent_id, policy, spawn_ctx.subagents):
        # Name the valid ids: a parent that guessed a child (e.g. a top-level
        # agent's name) otherwise gave up on delegating and did the work itself.
        allowed = [
            p.agent_id for p in _spawnable_profiles(spawn_ctx.subagents)
            if _is_allowed_child(p.agent_id, policy, spawn_ctx.subagents)
        ]
        return SubagentRunResult(
            run_id="-", agent_id=agent_id, status="denied",
            summary=f"'{agent_id}' may not be spawned here (denylist/allowlist/disabled). "
            f"Children you can spawn: {', '.join(allowed) or 'none'}.",
        )
    if spawns_used >= policy.max_spawns_per_thread:
        return SubagentRunResult(
            run_id="-", agent_id=agent_id, status="cap",
            summary="Spawn budget exhausted for this thread.",
        )

    # --- what the parent holds; the child's own declared tools join it below ---
    parent_core = list(getattr(spawn_ctx, "parent_core", []) or [])
    parent_rights = resolve_parent_rights(
        state, config, parent_core=parent_core, registry=spawn_ctx.registry
    )

    # --- active-provider inheritance + ordered-model failover ---
    from ziro.core.config import get_default_provider

    # The ledger count alone repeats: a background run never writes the ledger, so two runs could share an id,
    # one overwriting the other's transcript and resuming its child thread. The suffix makes it unique (#223).
    run_id = f"{parent_thread}::sub::{agent_id}::{spawns_used + 1}-{uuid.uuid4().hex[:12]}"
    if isinstance(cfg.get("subagent_run_id"), str):
        run_id = cfg["subagent_run_id"]
    call: SpawnCall | None = cfg.get("_spawn_call")
    records = _records(spawn_ctx)
    durable: _Durable | None = None
    if call is not None:
        run_id = spawn_run_id(parent_thread, agent_id, spawns_used, call)
        if records is not None:
            existing = await _find_run(records, parent_thread, call)
            if existing is not None:
                return await _reattach(existing, spawn_ctx=spawn_ctx, policy=policy, config=config)
            durable = _Durable(records, run_id)
        current = asyncio.current_task()
        if current is not None:
            _track(run_id, current)
    # A routed parent's checked pair binds a child that picks no route: policy allowed that pair,
    # not the instance's other tiers (#223).
    route = route or cfg.get("route")
    # A parent-chosen route (already validated by the spawn tool) moves the child
    # to that instance and runs the model the check saw.
    active_provider = route.instance if route is not None else (
        cfg.get("provider") or get_default_provider(getattr(spawn_ctx, "secret_store", None)))
    child_profile = _child_profile(agent_id, spawn_ctx.subagents)
    # F45 phase 5: an SDK-supplied prebuilt graph runs in place of a ziro-compiled one. Depth, caps,
    # allowlist and the ceiling still apply; the graph is bound already, so it has one candidate and no model.
    compiled = getattr(child_profile, "compiled", None)
    # F44: one schema check covers spawn, dispatch and skill forks; a bad schema
    # (argument or file default) is refused before anything compiles.
    fmt = response_format if response_format is not None else getattr(child_profile, "response_format", None)
    if compiled is not None:
        fmt = None
    if fmt is not None and (fmt_err := schema_problem(fmt)):
        return SubagentRunResult(
            run_id="-", agent_id=agent_id, status="denied", summary=f"response_format refused: {fmt_err}",
        )
    # The trust verdict hashes the whole plugin tree: do it once per spawn, off the event loop,
    # and hand it to get_child_graph (which builds its own profile) rather than re-hashing per attempt.
    trusted_fn = getattr(child_profile, "plugin_trusted", None)
    trusted_kw = {}
    if getattr(child_profile, "plugin_owner", None) and callable(trusted_fn):
        trusted_kw["trusted"] = await asyncio.to_thread(trusted_fn)
    run_kw: dict[str, str] = {}
    if route is not None and route.tier != "default":
        # The checked pair, not the tier re-read now: a queued child can start after the tier moved (#223).
        run_kw["model"] = route.model
    if effort is not None:
        run_kw["effort"] = effort
    candidates, reasoning_effort = (
        ([""], None) if compiled is not None
        else resolve_subagent_run_config(agent_id, active_provider, child_profile, policy, **run_kw))
    requires = tuple(getattr(child_profile, "requires", ()) or ()) if compiled is None else ()
    if requires:
        from ziro.subagents.routes import missing_requires

        # Failover walks every candidate, so each one must meet ``requires:``, not just the first.
        candidates = [m for m in candidates if not missing_requires(m, active_provider, requires)]
        if not candidates:
            return SubagentRunResult(
                run_id="-", agent_id=agent_id, status="denied",
                summary=f"No model for '{agent_id}' on {active_provider} is known to have "
                f"{', '.join(requires)}.",
            )
    if requires or effort is not None:
        from ziro.llm.capabilities import model_capabilities

        def _passes(m: str) -> bool:
            caps = model_capabilities(m, active_provider)
            return caps.tools is not False and (effort in (None, "off") or caps.reasoning is not False)

        # The spawn tool checked tools and effort on the first candidate only; failover may reach any (#223).
        candidates = [m for m in candidates if _passes(m)]
        if not candidates:
            return SubagentRunResult(
                run_id="-", agent_id=agent_id, status="denied",
                summary=f"No model for '{agent_id}' on {active_provider} supports tools"
                + (f" and effort {effort}." if effort not in (None, "off") else "."),
            )
    chosen_by: Literal["parent", "default"] = "parent" if route is not None or effort is not None else "default"
    route_name = route.name if route is not None else None
    logger.info(
        "spawn {}: route={} model={} effort={} chosen_by={}",
        agent_id, route_name, candidates[0] if candidates else None, reasoning_effort, chosen_by,
    )
    shown = _Shown(route=route_name, effort=reasoning_effort, chosen_by=chosen_by)
    # Skill scope (subagent-only): a child defined via ``*.agent.md`` may declare a
    # ``skills:`` allowlist. Threaded into the child config so its search_skills /
    # load_skill_ref see only those skills. Empty list ⇒ unscoped (full library).
    child_skills = list(getattr(child_profile, "skills", []) or [])
    from ziro.graph.approvals import ASK_HUMAN_KEY, OWNS_KEY

    parent_ask = cfg.get(ASK_HUMAN_KEY)
    wait_clock = cfg.get("_wait_clock")
    child_ask = parent_ask.child(
        agent_id, run_id, depth + 1, max_requests=policy.max_child_requests,
        clock=wait_clock,
    ) if parent_ask is not None and callable(getattr(parent_ask, "child", None)) else None
    # Memory write ceiling (C3): the child's kinds = its own write_scopes
    # (default: its own agent scope) intersected with this run's kinds, plus its
    # own agent scope. A parent that is itself a child passes its own threaded
    # ceiling down instead of the (wider) SpawnContext default.
    child_mem_write_kinds = child_write_kinds(
        _child_memory_config(child_profile),
        kinds_from(cfg["memory_write_kinds"]) if "memory_write_kinds" in cfg else spawn_ctx.memory_write_kinds,
    )
    # --- spawn permission ceiling (5.3): a HITL-gated parent must never yield a
    # shell- or write-capable child that bypasses its gate. Evaluated per spawn
    # (mode and grants can change after the graph was built); the child graph is
    # keyed on the ceiling-filtered rights so differently-gated spawns never
    # share a compiled child. Fail-closed: loading the parent's durable grants
    # with a broken store yields no grants (more withholding), never no ceiling.
    from ziro.subagents.ceiling import ceiling_withheld, load_parent_durable_grants

    from ziro.permissions.store import load_session_grants, session_of

    session_id = session_of(cfg)
    session_grants = load_session_grants(spawn_ctx.store, session_id) if session_id else set()

    not_held = declared_not_held(spawn_ctx.registry, child_profile, parent_rights)
    parent_rights |= not_held
    withheld_rights = ceiling_withheld(
        spawn_ctx.ceiling,
        parent_rights,
        not_held=not_held,
        config=config,
        source_of=spawn_ctx.registry.source_of,
        thread_grants=set(state.get("tool_permissions") or []),
        durable_grants=load_parent_durable_grants(spawn_ctx.store, config, spawn_ctx.ceiling),
        session_grants=frozenset(session_grants),
    )
    from ziro.permissions.commands import PARENT_COMMANDS_KEY, child_command_rules
    from ziro.permissions.mode import child_mode_keys, resolve_spec

    # The parent's command rules bind the child's shell too, so delegating is no way round them.
    parent_spec = resolve_spec(config, spawn_ctx.ceiling.modes_config)
    command_rules = child_command_rules(spawn_ctx.ceiling.policy, parent_spec, cfg)
    if compiled is not None and command_rules:  # a foreign graph would not read them: no shell for it
        withheld_rights |= {q for q in parent_rights if q.endswith(":run_shell")}
    ceiling_rights = parent_rights - withheld_rights
    # D87: a `#` run's disallowed-tools bind spawned children (and their descendants) too.
    turn_exclude = list(cfg.get("turn_exclude_tools") or [])
    if turn_exclude:
        ceiling_rights -= set(spawn_ctx.registry.expand(turn_exclude))
    # Reported over the FULL parent rights: the message names what the child
    # actually declared, not what survived the ceiling.
    reported: list[str] = []
    # D66: a missing key means no human can answer, so plugin agents stay toolless.
    headless = cfg.get("plugins_headless", True) is not False
    if withheld_rights and not (headless and getattr(child_profile, "plugin_owner", None)):
        reported = sorted(
            (withheld_rights - (not_held - _named_tools(
                spawn_ctx.registry, list(child_profile.load_tool_policy().core_tools))))  # a companion nobody named
            & resolve_child_allowed(
                spawn_ctx.registry, child_profile.load_tool_policy(), parent_rights,
                inherit=bool(getattr(child_profile, "inherit_tools", False)),
                exclude=getattr(child_profile, "disallowed_tools", ()),
            )
        )
        logger.info(
            "spawn {}: tools withheld by parent ceiling: {}", agent_id, ", ".join(reported)
        )
    if compiled is not None and reported:
        # ziro cannot strip tools from a foreign graph, so a gated parent refuses one that declares them
        return SubagentRunResult(
            run_id="-", agent_id=agent_id, status="denied", withheld=reported,
            summary=f"'{agent_id}' is a compiled child that declares tools the parent ceiling withholds: "
            f"{', '.join(reported)}. It cannot be spawned here.")
    from ziro.plugins.agents import agent_shell_allowed

    owner = getattr(child_profile, "plugin_owner", None)
    shell_ok = agent_shell_allowed(owner, cfg.get("plugin_gate")) if owner else False
    skill_lib = _child_skill_library(cfg, spawn_ctx, child_profile)
    # PR 8: the child shares the session's LSP manager (one server per language, not per agent) only when its
    # OWN tool view holds lsp:* tools: a read-only or plugin-owned child must not start a plugin server.
    lsp_manager = cfg.get("lsp_manager")
    child_tools: set[str] = set() if owner and headless else resolve_child_allowed(
        spawn_ctx.registry, child_profile.load_tool_policy(), ceiling_rights,
        inherit=bool(getattr(child_profile, "inherit_tools", False)),
        exclude=getattr(child_profile, "disallowed_tools", ()))
    if lsp_manager is not None and not any(n.startswith("lsp:") for n in child_tools):
        lsp_manager = None
    # a descendant keeps at least its parent's narrowing; a plugin agent never sees the user's or project's notes
    child_memory = getattr(child_profile, "agent_memory", None) or cfg.get("agent_memory") or ("project" if owner else None)
    first_message = _preloaded_task(task, child_profile, skill_lib)
    # 8.2: the root's session hooks reach the child's runner (get_child_graph folds and keys them)
    code_hooks = getattr(spawn_ctx.runner, "code_hooks", ())
    active_ids = frozenset(_parent_active_ids(cfg))
    file_stop = _file_stop_runner(child_profile)
    # 8.1: the child's mode is the parent's RESOLVED one (custom rules included) unless its file says otherwise
    child_modes = child_mode_keys(
        parent_spec, getattr(child_profile, "permission_mode", None),
        untrusted=bool(getattr(child_profile, "untrusted_project", False)))
    if spawn_ctx.runner is not None:
        try:
            from ziro.context.render import escape_context
            from ziro.graph.nodes import hook_feedback_label
            from ziro.hooks.models import HookEvent, hook_context

            # arun: off the loop, killed on cancel (a plugin hook can take seconds)
            start = await spawn_ctx.runner.arun(HookEvent.subagent_start, hook_context(
                HookEvent.subagent_start, config, state=state, tool_name=agent_id,
                event_data={"agent_id": run_id, "agent_type": agent_id}))
            if start.context_text:
                from ziro.plugins.text import clean_text, prompt_block

                body = clean_text(escape_context(start.context_text), 20000, keep_newlines=True)
                first_message = f"{first_message}\n\n{prompt_block(hook_feedback_label('SubagentStart'), body)}"
            for note in start.notices:
                logger.info("SubagentStart hook notice: {}", printable_ascii(note))
        except Exception:  # noqa: BLE001 - a hook must never break a subagent run
            pass
    if fmt is not None:
        first_message += "\n\n" + SUBMIT_INSTRUCTION
    last_error: Exception | None = None
    # Under a run budget the child counts down the parent's wait, not the run's clock;
    # shortcut: a background child gets the same window, though nobody waits on it.
    time_window = child_window(policy.timeout_s)
    for i, model in enumerate(candidates):
        if i > 0 and spawn_ctx.runner is not None:
            # failover is the one `auto` switch: tell PostModelSwitch hooks (own guard, so a hook
            # failure never counts as a model failure)
            try:
                from ziro.hooks.model_switch import model_switch_data, post_model_switch

                await post_model_switch(spawn_ctx.runner, config, parent_thread, model_switch_data(
                    candidates[i - 1], model, model, "auto", []))
            except Exception:  # noqa: BLE001 - a hook must never break a subagent run
                pass
        # --- cached compile + isolated, per-attempt thread ---
        child_graph = compiled if compiled is not None else get_child_graph(
            agent_id, ceiling_rights, store=spawn_ctx.store,
            checkpointer=spawn_ctx.checkpointer, registry=spawn_ctx.registry,
            provider=active_provider, model=model, reasoning_effort=reasoning_effort,
            subagents=spawn_ctx.subagents, headless=headless, agent_shell=shell_ok, **trusted_kw,
            code_hooks=code_hooks, plugin_gate=cfg.get("plugin_gate"), active_ids=active_ids,
            secret_store=spawn_ctx.secret_store,
            on_usage=spawn_ctx.on_usage,
        )
        # a compiled graph resumes its own raw interrupts on its own checkpointer, not the session's
        saver = getattr(compiled, "checkpointer", None) if compiled is not None else spawn_ctx.checkpointer
        tool_ran = threading.Event()
        child_config: "RunnableConfig" = {
            "configurable": {
                "thread_id": f"{run_id}::m{i}",   # FRESH thread per attempt — no cross-attempt resume
                "model_candidate_final": i == len(candidates) - 1,   # StopFailure fires only after the last failover
                "user_id": cfg.get("user_id", "default"),
                "agent_id": agent_id,                 # memory keyed ("memory", user_id, agent_id)
                **({"workspace": cfg["workspace"]} if cfg.get("workspace") else {}),
                **({"lsp_manager": lsp_manager} if lsp_manager is not None else {}),
                "subagent_depth": depth + 1,
                "child_tools": sorted(child_tools),   # what its own children inherit, not the root's tools
                **({"time_window": time_window} if time_window is not None else {}),
                "provider": active_provider,          # its own children resolve on this provider, not the root's
                **({"route": route} if route is not None else {}),   # and on this checked pair, unless they route
                "omit_agents_md": getattr(child_profile, "omit_agents_md", False),
                "scoped_skills": child_skills,
                "memory_write_kinds": child_mem_write_kinds,
                **({"agent_memory": child_memory} if child_memory else {}),
                "skill_library": skill_lib,
                "plugins_headless": cfg.get("plugins_headless", True),
                **child_modes,
                **({PARENT_COMMANDS_KEY: command_rules} if command_rules else {}),
                **({"plugin_gate": cfg["plugin_gate"]} if cfg.get("plugin_gate") is not None else {}),
                **({"turn_exclude_tools": turn_exclude} if turn_exclude else {}),
                # Thread-scoped plugins: the child inherits the PARENT thread's active
                # set (its own `::` thread is never indexed, so the resolver couldn't
                # recover it). active_ids_from_configurable reads this first.
                "plugin_active_ids": sorted(_parent_active_ids(cfg)),
                "parent_thread_id": parent_thread,
                "root_thread": cfg.get("root_thread", parent_thread),
                "child_tool_ran": tool_ran,
                **({OWNS_KEY: durable.owns} if durable is not None else {}),
                **({"_wait_clock": wait_clock} if wait_clock is not None else {}),
                **({ASK_HUMAN_KEY: child_ask} if child_ask is not None else {}),
                "session_id": session_id,
                **({"event_channel": cfg["event_channel"]} if cfg.get("event_channel") is not None else {}),
                **({"reasoning_effort": reasoning_effort} if reasoning_effort else {}),
                **({"response_format": fmt} if fmt is not None else {}),
                # a compiled graph must build its tools from this view; recovery cannot rebuild it
                **({"registry": spawn_ctx.registry.view(ceiling_rights), "compiled_child": True}
                   if compiled is not None else {}),
            },
            "recursion_limit": policy.child_recursion_count_default,
            "callbacks": config.get("callbacks", []),
            "metadata": {
                **config.get("metadata", {}), "subagent_run_id": run_id, "subagent_depth": depth + 1,
                "subagent_route": route_name, "subagent_model": model,
                "subagent_effort": reasoning_effort, "subagent_chosen_by": chosen_by,
            },
        }

        if durable is not None and call is not None:
            started = await durable.start(_record_fields(
                call, run_id=run_id, cfg=cfg, parent_thread=parent_thread, agent_id=agent_id, task=task, depth=depth + 1,
                attempt=i, model=model, provider=active_provider, route=route, effort=reasoning_effort, fmt=fmt,
                child_config=child_config, ceiling_rights=ceiling_rights, session_id=session_id))
            if not started:
                return SubagentRunResult(
                    run_id=run_id, agent_id=agent_id, status="error", withheld=reported, model=model, **shown,
                    summary="This subagent could not be recorded, so it was not started.", error="spawn record unavailable")

        async def finish(result: SubagentRunResult) -> SubagentRunResult:
            """Save the result before the thread goes (the cleanup skips a running child); a taken lease stops us."""
            result.tokens = await _thread_tokens(saver, child_config)
            if durable is not None and not await durable.finish(result):
                return _lost(run_id, agent_id)
            await _drop_child_thread(saver, child_config)
            return result

        # LangGraph warns on stderr when there is no checkpointer to apply it to
        durability: Literal["sync"] | None = "sync" if saver is not None else None
        drive = _Drive()
        try:
            # Fresh, EMPTY child state — parent history never crosses the boundary. One checkpoint per
            # run (an interrupt still saves); nothing reads the thread once the run ends (#241).
            final = await _invoke_child(
                child_graph, child_config, {"messages": [HumanMessage(content=first_message)]},
                agent_id=agent_id, run_id=run_id, depth=depth + 1, child_ask=child_ask,
                durability=durability, checkpointer=saver, drive=drive)
        except asyncio.CancelledError:
            await finish(SubagentRunResult(run_id=run_id, agent_id=agent_id, status="error", summary="Cancelled."))
            raise
        except GraphRecursionError:
            return await finish(SubagentRunResult(
                run_id=run_id, agent_id=agent_id, status="recursion",
                summary="Child hit its step limit before finishing.", withheld=reported,
                model=model, **shown,
            ))
        except GraphBubbleUp:
            raise   # HITL interrupt / command — propagate, never fail over
        except LeaseLost:
            return _lost(run_id, agent_id)  # another process drives this child now: nothing more from here
        except Exception as exc:  # noqa: BLE001 — a provider/model error → try the next candidate
            last_error = exc
            logger.warning("subagent run {} on model {} failed: {}; failing over", run_id, model, exc)
            ended = SubagentRunResult(
                run_id=run_id, agent_id=agent_id, status="error",
                summary="Child failed after running a tool or waiting for approval; it was not restarted.",
                error=str(exc), withheld=reported, model=model, **shown,
            )
            if drive.waited or (child_ask is not None and child_ask.requested) or tool_ran.is_set():
                return await finish(ended)
            await finish(ended)  # this attempt is over; the next one writes its own record
            continue

        messages = final.get("messages", []) if isinstance(final, dict) else []
        messages = await _stop_continuations(
            messages, spawn_ctx=spawn_ctx, config=config, state=state, agent_id=agent_id, run_id=run_id,
            graph=child_graph, child_config=child_config, durability=durability, durable=durable,
            file_stop=file_stop)
        return await finish(_completed_result(
            messages, spawn_ctx=spawn_ctx, parent_thread=parent_thread, run_id=run_id, agent_id=agent_id,
            fmt=fmt, child_ask=child_ask, drive=drive, reported=reported, model=model, shown=shown))

    return SubagentRunResult(
        run_id=run_id, agent_id=agent_id, status="error",
        summary=f"All {len(candidates)} candidate model(s) failed.",
        error=str(last_error) if last_error else "unknown",
        withheld=reported, **shown,
    )


async def _thread_tokens(checkpointer: object, child_config: "RunnableConfig") -> int | None:
    """Total tokens over a child thread's model replies; None without a readable checkpoint.
    Read at the end of an attempt, so it covers every Stop-hook continuation of that attempt."""
    try:
        snapshot = await checkpointer.aget_tuple(child_config)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - usage is a measurement, never a reason to fail a run
        return None
    if snapshot is None:
        return None
    messages = snapshot.checkpoint.get("channel_values", {}).get("messages", [])
    return sum(int((getattr(m, "usage_metadata", None) or {}).get("total_tokens", 0)) for m in messages)


async def _drop_child_thread(checkpointer: object, child_config: "RunnableConfig") -> None:
    """Delete a finished child attempt's checkpoints (and its own children's): the transcript and
    the parent's ledger hold its result. Best-effort: a kept thread is a leak, never a failed run."""
    try:
        thread_id = str(child_config["configurable"]["thread_id"])
        records = getattr(checkpointer, "spawn_records", None)
        if records is not None:
            run_id = thread_id.rsplit("::m", 1)[0]
            record = await records.get(run_id)
            if record is not None and record.get("status") == "running":
                return
        await checkpointer.adelete_thread(thread_id)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


async def _run_recovered(
    record: dict[str, object], *, spawn_ctx: SpawnContext, policy: SpawnPolicy, config: "RunnableConfig", ask,
) -> SubagentRunResult:
    """Drive a child whose process died, from its spawn record (6.4). The lease is already ours.

    The child graph is rebuilt for the record's provider and model: the ceiling is evaluated again against
    its stored rights (they only narrow) and an untrusted project or a headless run keeps a plugin agent
    toolless. It continues its own checkpointed thread with ``ainvoke(None)``: the journal stops re-runs
    and a pending gate asks again through the queue."""
    from ziro.graph.approvals import ASK_HUMAN_KEY, CHILD_TOOL_RAN_KEY, OWNS_KEY
    from ziro.subagents.routes import Route

    records = cast("SpawnRecordStore", _records(spawn_ctx))
    durable = _Durable(records, str(record["run_id"]))
    run_id, agent_id = durable.run_id, str(record["agent_id"])
    root_cfg = config.get("configurable") or {}
    conf = dict(cast("dict[str, object]", record["configurable"] or {}))
    child_config: "RunnableConfig" = {"configurable": conf}
    shown = _Shown(route=None, effort=cast("str | None", record.get("effort")), chosen_by="default")

    async def stop(summary: str, status: Literal["error", "recursion"] = "error") -> SubagentRunResult:
        result = SubagentRunResult(run_id=run_id, agent_id=agent_id, status=status, summary=summary, **shown)
        if not await durable.finish(result):
            return _lost(run_id, agent_id)
        await _drop_child_thread(spawn_ctx.checkpointer, child_config)
        return result

    # F45 5.1: a compiled child ran on an SDK-supplied graph that is not in the record,
    # so it cannot be rebuilt as a normal profile. Fail closed rather than recompiling it.
    if conf.get("compiled_child"):
        return await stop(
            "This subagent ran on an SDK-supplied compiled graph, which cannot be rebuilt from a "
            "spawn record, so its run was not continued.")

    try:
        profile = _child_profile(agent_id, spawn_ctx.subagents)
        if not _is_allowed_child(agent_id, policy, spawn_ctx.subagents):
            raise LookupError(agent_id)
    except Exception:  # noqa: BLE001 - a profile that is gone or no longer allowed cannot be rebuilt
        return await stop(f"'{agent_id}' no longer exists or may no longer be spawned, so its run was not continued.")

    from ziro.permissions.store import load_session_grants
    from ziro.subagents.ceiling import ceiling_withheld, load_parent_durable_grants

    session_id = cast("str | None", record.get("session_id"))
    stored = set(cast("list[str]", record["ceiling_rights"] or []))
    withheld = ceiling_withheld(
        spawn_ctx.ceiling, stored, config=config, source_of=spawn_ctx.registry.source_of,
        thread_grants=set(),  # the parent's thread grants are not at hand: fewer grants only narrow
        durable_grants=load_parent_durable_grants(spawn_ctx.store, config, spawn_ctx.ceiling),
        session_grants=frozenset(load_session_grants(spawn_ctx.store, session_id) if session_id else ()),
    )
    rights = stored - withheld
    headless = conf.get("plugins_headless", True) is not False
    trusted_kw: dict[str, bool] = {}
    trusted_fn = getattr(profile, "plugin_trusted", None)
    owner = getattr(profile, "plugin_owner", None)
    if owner and callable(trusted_fn):
        trusted_kw["trusted"] = await asyncio.to_thread(trusted_fn)
    from ziro.plugins.agents import agent_shell_allowed

    provider, model = str(record["provider"]), str(record["model"])
    effort = conf.get("reasoning_effort")
    # The rebuilt child uses the CURRENT profile's file hooks and the recovering host's code hooks, not the first run's.
    graph = get_child_graph(
        agent_id, rights, store=spawn_ctx.store, checkpointer=spawn_ctx.checkpointer, registry=spawn_ctx.registry,
        provider=provider, model=model, reasoning_effort=effort if isinstance(effort, str) else None,
        subagents=spawn_ctx.subagents, headless=headless,
        agent_shell=agent_shell_allowed(owner, root_cfg.get("plugin_gate")) if owner else False, **trusted_kw,
        code_hooks=getattr(spawn_ctx.runner, "code_hooks", ()), plugin_gate=root_cfg.get("plugin_gate"),
        active_ids=frozenset(_parent_active_ids(conf)),  # the stored set: the parent thread's, as spawned
        secret_store=spawn_ctx.secret_store,
        on_usage=spawn_ctx.on_usage,
    )
    depth = int(cast("int", record["depth"]) or 1)
    wait_clock = WaitClock()
    root_ask = ask if ask is not None else root_cfg.get(ASK_HUMAN_KEY)
    child_ask = root_ask.child(agent_id, run_id, depth, max_requests=policy.max_child_requests, clock=wait_clock) \
        if root_ask is not None and callable(getattr(root_ask, "child", None)) else None
    route_row = cast("dict[str, str] | None", record.get("route"))
    if route_row:
        from ziro.llm.capabilities import model_capabilities

        conf["route"] = Route(route_row["instance"], route_row["tier"], route_row["model"],
                              model_capabilities(route_row["model"], route_row["instance"]))
    tool_ran = threading.Event()
    skill_lib = _child_skill_library(root_cfg, spawn_ctx, profile)
    if getattr(profile, "untrusted_project", False) and conf.get("child_mode"):
        conf["child_mode_untrusted"] = True  # the project's trust NOW decides, not what it was when the child started
    from ziro.permissions.commands import PARENT_COMMANDS_KEY, child_command_rules
    from ziro.permissions.mode import resolve_spec

    # The rules it was spawned under, plus the recovering agent's own as they are now.
    if rules := child_command_rules(spawn_ctx.ceiling.policy, resolve_spec(config, spawn_ctx.ceiling.modes_config), conf):
        conf[PARENT_COMMANDS_KEY] = rules
    conf.update({
        "memory_write_kinds": kinds_from(conf.get("memory_write_kinds")), "skill_library": skill_lib,
        "_wait_clock": wait_clock, CHILD_TOOL_RAN_KEY: tool_ran, OWNS_KEY: durable.owns,
        **({"plugin_gate": root_cfg["plugin_gate"]} if root_cfg.get("plugin_gate") is not None else {}),
        **({ASK_HUMAN_KEY: child_ask} if child_ask is not None else {}),
        **({"event_channel": root_cfg["event_channel"]} if root_cfg.get("event_channel") is not None else {}),
    })
    step, has_messages = await _state_of(graph, child_config)
    # what is left of the current continuation (a Stop hook gives each one a fresh budget)
    used = max(0, step - int(cast("int", record.get("continuation_step")) or 0))
    remaining = policy.child_recursion_count_default - used
    if remaining <= 0:  # another step could run another tool past the cap
        return await stop("Child hit its step limit before finishing.", "recursion")
    child_config["recursion_limit"] = remaining
    child_config["callbacks"] = config.get("callbacks", [])
    child_config["metadata"] = {**config.get("metadata", {}), "subagent_run_id": run_id, "subagent_depth": depth,
                                "subagent_model": model, "recovered": True}
    fmt = cast("dict[str, object] | None", record.get("response_format"))
    first_input: object = None
    if not has_messages:  # it died before its first checkpoint: start it over, as the spawn would have
        first = _preloaded_task(str(record["task"]), profile, skill_lib)
        first_input = {"messages": [HumanMessage(content=first + ("\n\n" + SUBMIT_INSTRUCTION if fmt is not None else ""))]}
    durability: Literal["sync"] | None = "sync" if spawn_ctx.checkpointer is not None else None
    drive = _Drive()
    try:
        final = await _invoke_child(
            graph, child_config, first_input, agent_id=agent_id, run_id=run_id, depth=depth, child_ask=child_ask,
            durability=durability, checkpointer=spawn_ctx.checkpointer, drive=drive)
        messages = final.get("messages", []) if isinstance(final, dict) else []
        messages = await _stop_continuations(
            messages, spawn_ctx=spawn_ctx, config=config, state={}, agent_id=agent_id, run_id=run_id, graph=graph,
            child_config=child_config, durability=durability, durable=durable, file_stop=_file_stop_runner(profile))
    except LeaseLost:
        return _lost(run_id, agent_id)
    except asyncio.CancelledError:
        await stop("Cancelled.")
        raise
    except GraphRecursionError:
        return await stop("Child hit its step limit before finishing.", "recursion")
    except GraphBubbleUp:
        raise
    except Exception as exc:  # noqa: BLE001 - a recovered run is not failed over to another model
        logger.warning("recovered subagent run {} failed: {}", run_id, exc)
        return await stop(f"The recovered child failed: {type(exc).__name__}.")
    result = _completed_result(
        messages, spawn_ctx=spawn_ctx, parent_thread=str(record["parent_thread"]), run_id=run_id, agent_id=agent_id,
        fmt=fmt, child_ask=child_ask, drive=drive, reported=[], model=model, shown=shown)
    if not await durable.finish(result):
        return _lost(run_id, agent_id)
    await _drop_child_thread(spawn_ctx.checkpointer, child_config)
    return result


def _user_of(config: "RunnableConfig") -> str:
    return str((config.get("configurable") or {}).get("user_id", "default"))


async def mark_detached(spawn_ctx: SpawnContext, run_id: str) -> None:
    """A foreground child escalated to a background handle: its record says so, so a restart recovers it as one."""
    records = _records(spawn_ctx)
    if records is None or run_id not in _RUN_FUTURES:
        return
    from ziro.subagents.leases import keeper_for

    try:
        await records.set_background(run_id, keeper_for(records).owner_key, True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("background state for {} not saved: {}", run_id, type(exc).__name__)


async def orphaned_children(spawn_ctx: SpawnContext, root_thread: str, user_id: str) -> list[dict[str, object]]:
    """The root's ``running`` children that no live process holds: lease expired or owner provably dead
    (never this process's own), deepest first. Scoped to this workspace and user."""
    from ziro.core.paths import data_identity
    from ziro.subagents.leases import OwnerId, keeper_for, owner_is_dead

    records = _records(spawn_ctx)
    if records is None:
        return []
    keeper = keeper_for(records)
    now = time.time()
    orphans = []
    for row in await records.running_for_root(root_thread, data_identity(), user_id):
        if row["owner"] == keeper.owner_key:
            continue
        try:
            dead = bool(row["owner"]) and owner_is_dead(OwnerId.decode(str(row["owner"])))
        except (TypeError, ValueError):
            dead = False
        if dead or float(cast("float", row["lease_until"]) or 0) < now:
            orphans.append(row)
    return sorted(orphans, key=lambda r: -int(cast("int", r["depth"]) or 0))


async def recover(root_thread: str, *, spawn_ctx: SpawnContext, policy: SpawnPolicy, config: "RunnableConfig",
                  ask=None) -> list[str]:
    """Start driving every orphaned child of ``root_thread``, deepest first; return their run ids.

    Foreground children register in the run registry, so the parent's step that runs its spawn call again
    attaches to them. A background child gets a handle in the thread's registry and reports through
    ``on_subagent_done`` as it would have."""
    records = _records(spawn_ctx)
    driven: list[str] = []
    for row in await orphaned_children(spawn_ctx, root_thread, _user_of(config)):
        if records is None or not await _take(records, row):
            continue  # another process took it first
        run_id = str(row["run_id"])
        coro = _run_recovered(row, spawn_ctx=spawn_ctx, policy=policy, config=config, ask=ask)
        if row["background"]:
            parent = str(row["parent_thread"])
            n = _SUB_SEQ.get(parent, 0) + 1
            _SUB_SEQ[parent] = n
            bg = BackgroundSubagent(coro, run_id, on_done=spawn_ctx.on_subagent_done, detached=True,
                                    approval_queue=getattr(ask, "_queue", None))
            _SUB_BG.setdefault(parent, {})[f"sub_{n}"] = bg
            _track(run_id, bg._task)
        else:
            _track(run_id, asyncio.ensure_future(coro))
        driven.append(run_id)
    return driven


async def abandon(root_thread: str, *, spawn_ctx: SpawnContext, config: "RunnableConfig") -> list[str]:
    """"Leave it": every orphaned child of the root becomes ``error`` and is not driven. Their threads are
    left to the cleanup of 6.5 (the record is no longer ``running``)."""
    records = _records(spawn_ctx)
    left: list[str] = []
    for row in await orphaned_children(spawn_ctx, root_thread, _user_of(config)):
        if records is None or not await _take(records, row):
            continue
        run_id = str(row["run_id"])
        if (driver := _RUN_FUTURES.get(run_id)) is not None:
            driver.cancel()
        result = SubagentRunResult(
            run_id=run_id, agent_id=str(row["agent_id"]), status="error",
            summary="This subagent was running when ziro stopped, and was left unfinished.")
        await _Durable(records, run_id).finish(result)
        left.append(run_id)
    return left


async def run_subagents(
    tasks: list[dict],
    *,
    state: dict,
    config: "RunnableConfig",
    spawn_ctx: SpawnContext,
    policy: SpawnPolicy,
) -> list[SubagentRunResult]:
    """Parallel fan-out: run several children concurrently under a semaphore.

    Gather-and-batch (no mid-run dribble); ordered by input. Each child still counts
    toward the per-thread cap via the shared ``state["subagent_runs"]`` length plus
    its index, so the batch cannot blow past ``max_spawns_per_thread``.
    """
    from ziro.core.resources import subagent_caps

    max_parallel, _ = subagent_caps(policy)
    sem = asyncio.Semaphore(max(1, max_parallel))
    base_used = len(state.get("subagent_runs", []) or [])

    async def _one(i: int, t: dict) -> SubagentRunResult:
        async with sem:
            # Synthesize a per-task spawns_used offset so namespacing + cap stay sane.
            local_state = dict(state)
            local_state["subagent_runs"] = list(state.get("subagent_runs", []) or []) + [
                {"run_id": f"__pending_{j}", "agent_id": "?", "status": "pending", "summary": ""}
                for j in range(i)
            ]
            base = (config.get("configurable") or {}).get("_spawn_call")
            task_config = config if base is None else cast("RunnableConfig", {**config, "configurable": {
                **(config.get("configurable") or {}), "_spawn_call": {**base, "index": i}}})
            return await run_subagent(
                t["agent_id"], t["task"], state=local_state, config=task_config,
                spawn_ctx=spawn_ctx, policy=policy,
                **_route_kw(t.get("route"), t.get("effort"), t.get("response_format")),
            )

    return list(await asyncio.gather(*[_one(i, t) for i, t in enumerate(tasks)]))


# --------------------------------------------------------------------------- #
# The registry every spawned child lands in at birth, detached or not (mirrors
# ``_BG`` in tools/shell.py). A detached entry survives across turns only while
# the event loop lives, which is true interactively and for a TUI-parity -p run
# (its loop lives until print_once has drained the run), and false for an
# unattended queue job (``asyncio.run`` closes the loop at turn end), so
# ``spawn_subagent`` forces ``detached=False`` there (see tool.py, keyed on
# ``configurable["interactive"]``). An inline (non-detached) entry is
# also registered here for the duration of the wait, which is what makes
# read/kill/timeout-escalation work on a foreground run too. Reaped at thread
# teardown by ``close_subagent_bg`` beside ``close_bash_session`` (see
# runner.py/session.py).
# --------------------------------------------------------------------------- #
class BackgroundSubagent:
    """Holds one detached ``run_subagent`` task + its live status/result.

    The done-callback records the result (or a failed/cancelled status) and then
    fires an optional ``on_done`` sink — the Phase-2 completion push (default None
    ⇒ poll-only). Not a security boundary: ``run_subagent`` already applied the
    F09 rights intersection + policy before this ever spawned.
    """

    def __init__(
        self,
        coro,
        run_id: str,
        on_done=None,
        detached: bool = True,
        initial_status: str = "running",
        wait_clock: WaitClock | None = None,
        approval_queue: "ApprovalQueue | None" = None,
    ):
        self.run_id = run_id
        self.status = initial_status  # queued | running | completed | failed | cancelled
        self.result: SubagentRunResult | None = None
        # True only when the run actually detached. A child awaited inline stays
        # False so it never consumes the max_background budget.
        self.detached = detached
        self.wait_clock = wait_clock
        self.approval_queue = approval_queue
        self._on_done = on_done
        self._task = asyncio.ensure_future(coro)
        self._task.add_done_callback(self._finish)

    def mark_running(self) -> None:
        """Flip queued to running once the parallel semaphore admits this child."""
        if self.status == "queued":
            self.status = "running"

    async def wait(self) -> None:
        """Block until this run finishes. ``shield`` keeps the run alive when the
        CALLER is cancelled, which is the escalation path (the caller wraps this
        in ``wait_for``). A crash is swallowed here because ``_finish`` has
        already recorded status and result."""
        try:
            await asyncio.shield(self._task)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - status/result already recorded
            pass

    def _finish(self, task) -> None:
        try:
            self.result = task.result()
            self.status = self.result.status if self.result else "completed"
        except asyncio.CancelledError:
            self.status = "cancelled"
            return  # a reap/kill cancelled it — no completion push
        except Exception as exc:  # noqa: BLE001 — a child crash must not raise here
            self.status = "failed"
            logger.warning("background subagent {} failed: {}", self.run_id, exc)
        # Read at completion time, not at registration time: an inline run that
        # escalated to detached mid-wait has detached=True by the time it gets
        # here, so it still notifies. A run that stayed inline the whole way
        # never fires: its result already returned in the tool's own response,
        # and the handle it would name was already dropped.
        if self.detached and self._on_done is not None:
            try:
                aid = self.result.agent_id if self.result else "?"
                self._on_done(self.run_id, aid, self.status)
            except Exception as exc:  # noqa: BLE001 — a sink error must never crash the cb
                logger.warning("on_subagent_done sink error: {}", exc)

    def cancel(self) -> None:
        if self.approval_queue is not None:
            self.approval_queue.cancel_runs({self.run_id})
        if not self._task.done():
            self._task.cancel()


async def await_with_wait_clock(bg: BackgroundSubagent, timeout_s: float) -> bool:
    """Wait for a run, excluding the time this run and its descendants await approval.

    Return True when active-run time exhausts the budget. The background task remains
    alive on timeout so each caller can apply its own cancellation/escalation policy.
    """
    clock = bg.wait_clock
    started_at = time.monotonic()
    done_t = asyncio.ensure_future(bg.wait())
    try:
        while not done_t.done():
            now = time.monotonic()
            running = clock.running(now) if clock is not None else now - started_at
            remaining = timeout_s - running
            if remaining <= 0:
                return True
            if clock is None:
                await asyncio.wait({done_t}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                continue
            clock.changed.clear()
            changed_t = asyncio.ensure_future(clock.changed.wait())
            try:
                await asyncio.wait({done_t, changed_t},
                                   timeout=None if clock.open_waits else remaining,
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                if not changed_t.done():
                    changed_t.cancel()
        return False
    finally:
        if not done_t.done():
            done_t.cancel()

# Process-lifetime registry: {thread_id: {handle: BackgroundSubagent}}.
_SUB_BG: dict[str, dict[str, BackgroundSubagent]] = {}
_SUB_SEQ: dict[str, int] = {}

# Per-thread fan-out semaphore for detached dispatch, plus the size it was built
# with. Sized from max_parallel on first use; cleared with the thread's runs in
# close_subagent_bg. A thread can switch agents mid-conversation (a different
# subagent_policy, a different max_parallel), so a later call may ask for a
# different size than the one already in force: the semaphore is never rebuilt
# (a live fan-out may hold permits on it), the mismatch is only logged.
_SUB_SEM: dict[str, tuple[asyncio.Semaphore, int]] = {}


def _thread_sem(thread_id: str, size: int) -> asyncio.Semaphore:
    entry = _SUB_SEM.get(thread_id)
    if entry is None:
        sem = asyncio.Semaphore(max(1, size))
        _SUB_SEM[thread_id] = (sem, size)
        return sem
    sem, in_force = entry
    if size != in_force:
        logger.warning(
            "subagent fan-out semaphore for thread {} was built with max_parallel={}; "
            "requested max_parallel={} is ignored (never rebuilt while children may "
            "hold permits)",
            thread_id, in_force, size,
        )
    return sem


def _route_kw(
    route: "Route | None", effort: str | None, response_format: dict[str, object] | None = None
) -> _RouteKw:
    """``route``/``effort``/``response_format`` kwargs for ``run_subagent``, only the
    ones that are set (a plain spawn calls it exactly as before)."""
    kw = _RouteKw()
    if route is not None:
        kw["route"] = route
    if effort is not None:
        kw["effort"] = effort
    if response_format is not None:
        kw["response_format"] = response_format
    return kw


def start_background_subagent(
    agent_id: str,
    task: str,
    *,
    state: dict,
    config: "RunnableConfig",
    spawn_ctx: SpawnContext,
    policy: SpawnPolicy,
    on_done=None,
    detached: bool = True,
    gate_parallel: bool = False,
    route: "Route | None" = None,
    effort: str | None = None,
    response_format: dict[str, object] | None = None,
) -> str:
    """Register a ``run_subagent`` run and return its ``sub_N`` handle at once.

    Every child goes through here, detached or not. A caller that wants to block
    awaits ``get_background_subagent(thread_id, handle).wait()``. Registering
    first is what makes read, kill, and timeout escalation work for a blocking
    child, which was impossible when blocking spawns bypassed the registry.

    ``state`` is snapshotted (shallow copy) so the run never reads live parent
    state later. ``gate_parallel`` routes the run through the thread's
    ``max_parallel`` semaphore and starts it in the ``queued`` status.
    """
    thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
    n = _SUB_SEQ.get(thread_id, 0) + 1
    _SUB_SEQ[thread_id] = n
    handle = f"sub_{n}"
    snapshot = dict(state)
    configurable = dict((config.get("configurable") or {}))
    config = {**config, "configurable": configurable}
    wait_clock = WaitClock(configurable.get("_wait_clock"))
    configurable["_wait_clock"] = wait_clock
    configurable["subagent_run_id"] = (
        f"{thread_id}::sub::{agent_id}::{len(snapshot.get('subagent_runs', []) or []) + 1}-"
        f"{uuid.uuid4().hex[:12]}"
    )
    spawn_call: SpawnCall | None = configurable.get("_spawn_call")
    if spawn_call is not None:
        configurable["subagent_run_id"] = spawn_run_id(
            thread_id, agent_id, len(snapshot.get("subagent_runs", []) or []), spawn_call)
    run_id = str(configurable["subagent_run_id"])
    existing = next(
        (handle for handle, item in _SUB_BG.get(thread_id, {}).items() if item.run_id == run_id),
        None,
    )
    if existing is not None:
        return existing
    ask = configurable.get("ask_human")
    approval_queue = getattr(ask, "_queue", None)
    holder: list[BackgroundSubagent] = []
    route_kw = _route_kw(route, effort, response_format)

    async def _body() -> SubagentRunResult:
        # run_subagent is looked up on the module at call time so tests that
        # monkeypatch it keep working.
        if gate_parallel:
            from ziro.core.resources import subagent_caps

            max_parallel, _ = subagent_caps(policy)
            async with _thread_sem(thread_id, max_parallel):
                holder[0].mark_running()
                return await run_subagent(
                    agent_id, task, state=snapshot, config=config,
                    spawn_ctx=spawn_ctx, policy=policy, **route_kw,
                )
        return await run_subagent(
            agent_id, task, state=snapshot, config=config,
            spawn_ctx=spawn_ctx, policy=policy, **route_kw,
        )

    bg = BackgroundSubagent(
        _body(),
        run_id=configurable["subagent_run_id"],
        on_done=on_done,
        detached=detached,
        initial_status="queued" if gate_parallel else "running",
        wait_clock=wait_clock,
        approval_queue=approval_queue,
    )
    holder.append(bg)
    _SUB_BG.setdefault(thread_id, {})[handle] = bg
    return handle


def list_background_subagents(thread_id: str) -> list[dict]:
    """Snapshot of a thread's background subagents for the ``/tasks`` view:
    ``[{handle, run_id, status}]``."""
    return [
        {"handle": h, "run_id": bg.run_id, "status": bg.status}
        for h, bg in _SUB_BG.get(thread_id, {}).items()
    ]


def read_background_subagent(
    thread_id: str, handle: str
) -> tuple[str, SubagentRunResult | None]:
    """Return ``(status, result-or-None)`` for a detached run. Unknown handle →
    ``("unknown", None)``."""
    bg = _SUB_BG.get(thread_id, {}).get(handle)
    if bg is None:
        return "unknown", None
    return bg.status, bg.result


def get_background_subagent(
    thread_id: str, handle: str
) -> "BackgroundSubagent | None":
    """The live run object for a handle, or None. Used by the inline path to
    await a run it just registered."""
    return _SUB_BG.get(thread_id, {}).get(handle)


def drop_background_subagent(thread_id: str, handle: str) -> None:
    """Forget a finished run WITHOUT cancelling it. The inline path calls this
    after it has already returned the result, so the registry holds live runs
    only. ``kill_background_subagent`` is the cancelling variant."""
    _SUB_BG.get(thread_id, {}).pop(handle, None)


def count_thread_spawns(thread_id: str) -> int:
    """Monotonic total of every child ever registered for this thread, detached
    or not (``_SUB_SEQ``). Used to bound ``max_spawns_per_thread`` on the
    detached paths: a detached child never writes its result back into
    ``state["subagent_runs"]``, so the parent-state length ``run_subagent``
    itself checks never grows across a batch of detached spawns. Cleared at
    thread teardown alongside ``_SUB_BG``."""
    return _SUB_SEQ.get(thread_id, 0)


def count_background_subagents(thread_id: str) -> int:
    """Running DETACHED runs for a thread, the ``max_background`` cap. Queued
    children (waiting on the fan-out semaphore) and children being awaited
    inline are both excluded."""
    return sum(
        1
        for bg in _SUB_BG.get(thread_id, {}).values()
        if bg.status == "running" and bg.detached
    )


def kill_background_subagent(thread_id: str, handle: str) -> bool:
    """Cancel + drop one detached run. False if no such handle."""
    bg = _SUB_BG.get(thread_id, {}).pop(handle, None)
    if bg is None:
        return False
    bg.cancel()
    return True


def close_subagent_bg(thread_id: str) -> None:
    """Cancel + drop every detached run for ``thread_id`` (thread switch / ``/new`` /
    ``/user`` switch). No-op if none. Mirrors ``close_bash_session``."""
    for bg in _SUB_BG.pop(thread_id, {}).values():
        bg.cancel()
    _SUB_SEQ.pop(thread_id, None)
    _SUB_SEM.pop(thread_id, None)


def close_all_subagent_bg() -> None:
    """Cancel + drop every detached run (process shutdown)."""
    for bucket in _SUB_BG.values():
        for bg in bucket.values():
            bg.cancel()
    _SUB_BG.clear()
    _SUB_SEQ.clear()
    _SUB_SEM.clear()
