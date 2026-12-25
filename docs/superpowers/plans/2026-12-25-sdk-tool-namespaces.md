# SDK Tool Namespaces (#243) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A host can register its tools under its own namespace, for example `crm:lookup`, and a bad namespace fails when the agent is constructed.

**Architecture:** `ToolConfig.core` and `ToolConfig.deferred` accept `(namespace, tool)` pairs beside bare tools. One helper turns an entry into `(tool, namespace)`; `SpecProfile` uses it for the core names and for `extra_tool_entries()`, whose consumer (`tools/bootstrap.py:185-188`) already registers by namespace.

**Tech Stack:** Python 3.11, frozen dataclasses, langchain-core tools, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-open-issues-design.md` section 5.7.

## Global Constraints

- A bare `BaseTool` stays in `custom`. No existing call changes meaning.
- A host namespace matches `[A-Za-z0-9_-]+` in full.
- Validation raises `ValueError` at construction, so it covers `create_agent(tools=...)`, `spec=` and child `AgentSpec` objects alike.
- Host namespaces get the same trust as `custom`; do not add them to `BUILTIN_NAMESPACES`.
- `spec.py` keeps its lazy langchain import (`BaseTool` only under `TYPE_CHECKING`).
- No em-dashes in user-facing text.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.
- Branch `feat/sdk-tool-namespaces` off master. Before a push, check that the gh account matches `git config user.email`.

## Review Focus

1. **A host tool gains built-in trust.** `("fs", tool)` would match `fs:*` rules and skip the untrusted-content checks. Expected: `ValueError`. Test: Task 1 `test_builtin_namespace_refused`.
2. **A colon in the namespace.** `resolve_qualified_name` splits on the first `:`, so `("a:b", t)` could never resolve. Expected: `ValueError`. Test: Task 1 `test_malformed_namespace_refused`.
3. **Two tools under one qualified name.** `register` overwrites silently. Expected: `ValueError` naming both. Test: Task 1 `test_duplicate_qualified_name_refused`.
4. **An MCP server with the same name.** Today the server is skipped with a log line. Expected for an explicit host namespace: `ValueError`; for `custom`: unchanged. Test: Task 1 `test_mcp_server_clash_refused` and `test_custom_server_clash_still_only_warns`.
5. **The same bare name in two namespaces.** Expected: both are callable. Test: Task 2 `test_same_bare_name_in_two_namespaces_both_bound`.

---

### Task 1: Accept and validate pairs

**Files:**
- Modify: `packages/ziro-core/src/ziro/spec.py:43-56` (`ToolConfig`), and `AgentSpec` (no `__post_init__` today)
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py:50` (`CUSTOM_NAMESPACE` moves to `spec.py`; keep the import here)
- Test: `tests/test_sdk_tool_namespaces.py`; `tests/test_agent_spec.py` unchanged

**Interfaces:**
- Consumes: `is_builtin_namespace` from `ziro.tools.namespaces` (no imports of its own).
- Produces, in `spec.py`: `ToolEntry = Union["BaseTool", tuple[str, "BaseTool"]]`; `core: tuple[Union[str, ToolEntry], ...]`; `deferred: tuple[ToolEntry, ...]`.
- Produces: `ToolConfig.host_tools(self) -> tuple[list[tuple[BaseTool, str]], list[tuple[BaseTool, str]]]`, the core and deferred `(tool, namespace)` pairs in order, strings left out.
- Produces: `ToolConfig.__post_init__` with the namespace checks, and `AgentSpec.__post_init__` with the MCP clash check.

Rules:
- The same tool object listed in both `core` and `deferred` stays legal (`tests/test_spec_profile.py:63` does it). A duplicate is an error only when the objects differ.
- Two different bare tools with one name in `custom` overwrite silently today. That is now an error too; list it in the PR as the one behaviour change.
- Messages:
  - `tool namespace 'fs' is built in; choose another name`
  - `tool namespace 'a:b' is not valid; use letters, digits, '_' and '-'`
  - `two different tools are named 'crm:lookup'`
  - `'crm' is both a tool namespace and an MCP server; rename one`

- [ ] **Step 1: Write the failing tests**
  - `test_pair_is_accepted_in_core_and_deferred`: `ToolConfig(core=(("crm", a),), deferred=(("crm", b),)).host_tools() == ([(a, "crm")], [(b, "crm")])`.
  - `test_bare_tool_stays_custom`: namespace is `custom`.
  - `test_builtin_namespace_refused`: parametrized over `sorted(BUILTIN_NAMESPACES)`; the message contains the name.
  - `test_malformed_namespace_refused`: `""`, `"a:b"`, `"a b"`, `"a*"`, and `"crm\n"`.
  - `test_duplicate_qualified_name_refused`, and `test_same_object_in_both_tiers_allowed`.
  - `test_mcp_server_clash_refused`: `AgentSpec(tools=ToolConfig(core=(("crm", a),)), mcp_servers={"crm": {...}})` raises.
  - `test_plugin_style_server_clash_refused`: the server key `crm:x` raises as well, since `_reserved_namespace` compares the part before the colon.
  - `test_custom_server_clash_still_only_warns`: a bare tool plus a server named `custom` constructs.
- [ ] **Step 2: Run** `uv run pytest tests/test_sdk_tool_namespaces.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Use `re.fullmatch`, not `match` with `$`, which accepts a trailing newline.
- [ ] **Step 4: Run** the new file, `tests/test_agent_spec.py`, `tests/test_create_agent.py`, and mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sdk): accept (namespace, tool) pairs in ToolConfig`.

### Task 2: Register and bind under the namespace

**Files:**
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py:155-179` (`load_tool_policy`, `extra_tool_entries`)
- Test: `tests/test_sdk_tool_namespaces.py`; `tests/test_spec_profile.py`, `tests/test_spec_injection.py` and `tests/test_reserved_namespaces.py` unchanged

**Interfaces:**
- Consumes: `ToolConfig.host_tools()`.
- Produces: `load_tool_policy().core_tools` with `crm:lookup` for a pair, in the order written, mixed with string entries. `extra_tool_entries()` returns core pairs then deferred pairs, as today.
- `create_agent(tools=[...])` needs no change: it wraps the list in `ToolConfig(core=tuple(tools))` (`agent.py:800-805`). Widen its annotation only.

- [ ] **Step 1: Write the failing tests**
  - `test_core_order_is_kept`: `core=("rag:search_rag", ("crm", a), b)` gives `["rag:search_rag", "crm:a", "custom:b"]`.
  - `test_registry_holds_host_namespace`: `build_local_registry(InMemoryStore(), profile=...)` has `crm:lookup` with source `local`.
  - `test_deferred_pair_loads_by_qualified_name`: `load_tools(["crm:lookup"])` activates it.
  - `test_wildcard_core_entry_covers_host_namespace`: `core=("crm:*",)` with a deferred pair binds it every turn. If wildcards expand before host tools register, fix the order.
  - `test_same_bare_name_in_two_namespaces_both_bound`: `("crm", lookup)` and `("erp", lookup)`, both deferred and loaded, are bound as `crm_lookup` and `erp_lookup`. Two core tools with one bare name collide in `bound_tools` (`graph/nodes.py:86-87`), where the later one wins. Assert the outcome after the fix below.
  - `test_permission_rule_applies`: `deny: ["crm:*"]` blocks the call through `create_agent` with a scripted model.
  - `test_host_namespace_is_not_trusted_local`: `_has_untrusted_content` gives the same answer for `crm` as for `custom`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** For core clashes, refuse in `ToolConfig.__post_init__`: two host core tools with the same bare name raise `two core tools are named 'lookup'; make one deferred or rename it`. This is smaller than aliasing core tools, whose bare names the agent node relies on.
- [ ] **Step 4: Run** the full suite and mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sdk): register host tools under their own namespace`.

### Task 3: Docs

**Files:**
- Modify: `apps/docs/reference/sdk.mdx:81-84`; the `ToolConfig` docstring in `spec.py`

- [ ] **Step 1:** Replace the paragraph: a bare tool registers under `custom`; `("crm", lookup)` registers `crm:lookup`; permission rules, `load_tools` and hook matchers use that name. Show one six-line example. State which names are refused, and that a server clashing with an explicit namespace now raises while a server named `custom` is still skipped with a warning.
- [ ] **Step 2:** Run the example as a script with a fake model. Expected: it constructs and lists `crm:lookup`.
- [ ] **Step 3: Commit** `docs(sdk): tool namespaces`.

## Done when

- `create_agent(tools=[("crm", lookup)])` offers the tool, and `deny: ["crm:*"]` blocks it.
- All existing SDK tests pass without edits.
- #243 is closed by the PR.
