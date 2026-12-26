# SDK Tool Namespaces and Replaceable Built-ins (#243) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A host can register its tools under its own namespace, for example `crm:lookup`, and a bad namespace fails when the agent is constructed. A host tool can never replace a built-in by accident; `replace=` does it on purpose (owner decision, 2026-12-26).

**Architecture:** `ToolConfig.core` and `ToolConfig.deferred` accept `(namespace, tool)` pairs beside bare tools. One helper turns an entry into `(tool, namespace)`; `SpecProfile` uses it for the core names and for `extra_tool_entries()`, whose consumer (`tools/bootstrap.py:185-188`) already registers by namespace.

**Tech Stack:** Python 3.11, frozen dataclasses, langchain-core tools, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-open-issues-design.md` section 5.7.

## Global Constraints

- A bare `BaseTool` stays in `custom`. Existing calls keep their meaning, except the name clashes that now raise (Task 1).
- Every check runs when `ToolConfig` or `AgentSpec` is constructed, before any turn. MCP tools are unchanged: they are known only once a server connects, and a clashing one is already offered as `server_tool`.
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
5. **The same bare name in two namespaces.** Expected: deferred tools are both callable (Task 2 `test_same_bare_name_in_two_namespaces_both_bound`); two core tools raise (Task 1 `test_two_core_tools_with_one_name_refused`).
6. **A host tool named like a built-in.** Today `custom:read_file` silently replaces `fs:read_file`, and a host `run_shell` is allowed where the built-in is denied. Expected: `ValueError`. Test: Task 1 `test_builtin_name_refused`.
7. **A replacement that slips out of the built-in's rules.** Expected: same qualified name, so permissions, modes and hooks still apply. Test: Task 3 `test_rules_and_hooks_see_the_builtin_name`.
8. **A path that still runs the built-in.** `@file` references build their own `read_file`. Test: Task 3 `test_file_reference_uses_the_replacement`.
9. **Two agents in one process.** A child compiled for one tenant must never run with another's tools. Test: Task 3 `test_two_agents_do_not_share_a_child`.

---

### Task 1: Accept and validate pairs

**Files:**
- Modify: `packages/ziro-core/src/ziro/spec.py:44-57` (`ToolConfig`), and `AgentSpec` (no `__post_init__` today)
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py:50` (`CUSTOM_NAMESPACE` moves to `spec.py`; keep the import here)
- Test: `tests/test_sdk_tool_namespaces.py`; `tests/test_agent_spec.py` unchanged

**Interfaces:**
- Consumes: `is_builtin_namespace` from `ziro.tools.namespaces` (no imports of its own).
- Produces, in `spec.py`: `ToolEntry = Union["BaseTool", tuple[str, "BaseTool"]]`; `core: tuple[Union[str, ToolEntry], ...]`; `deferred: tuple[ToolEntry, ...]`.
- Produces: `ToolConfig.host_tools(self) -> tuple[list[tuple[BaseTool, str]], list[tuple[BaseTool, str]]]`, the core and deferred `(tool, namespace)` pairs in order, strings left out.
- Produces, in `tools/namespaces.py`: `BUILTIN_TOOL_NAMES: frozenset[str]`, the bare name of every tool Ziro can register, whether or not it is enabled now, plus the discovery tools and `submit_result`. A test builds a registry with every option on, adds the subagent, LSP and meta tools and `submit_result`, asserts that its namespaces equal `BUILTIN_NAMESPACES`, and then compares the names. A default registry omits several, so it would not do.
- Produces: `ToolConfig.__post_init__` with the namespace and name checks, and `AgentSpec.__post_init__` with the MCP clash check.

Rules:
- The same tool object listed in both `core` and `deferred` stays legal (`tests/test_spec_profile.py:63` does it). A duplicate is an error only when the objects differ.
- Two different bare tools with one name in `custom` overwrite silently today. That is now an error too; list it in the PR as the one behaviour change.
- A core tool (any namespace) or a bare deferred tool named like a built-in is an error, even if that built-in is switched off, so enabling it later cannot cause a clash. A deferred tool in its own namespace may share the name: it is offered as `namespace_tool` while the built-in is bound, else under its bare name. Two groups are refused in every namespace, because the engine finds them by bare name: `submit_result` and the discovery tools.
- Two core tools with one bare name are an error, because core tools are bound by bare name and the later one would win.
- Five tests in `tests/test_ask_in_place.py` pass host tools named `run_shell`, `ask_user_question` and `request_handoff` and will raise. Rename the tool, or name the built-in as a string. No other test in the files that build a `ToolConfig` or call `create_agent` is affected (tried 2026-12-26).
- Messages:
  - `'read_file' is a built-in tool; rename yours, or pass replace={'fs:read_file': ...} to replace it` (without the second half when the built-in is not replaceable)
  - `two core tools are named 'lookup'; make one deferred or rename it`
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
  - `test_builtin_name_refused`: parametrized over `sorted(BUILTIN_TOOL_NAMES)`, for core, core with a namespace, and bare deferred. `test_namespaced_deferred_may_share_a_builtin_name`.
  - `test_builtin_names_match_the_registered_tools`.
  - `test_two_core_tools_with_one_name_refused`.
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
- `create_agent(tools=[...])` needs no change: it wraps the list in `ToolConfig(core=tuple(tools))` (`agent.py:808-813`). Widen its annotation only.

- [ ] **Step 1: Write the failing tests**
  - `test_core_order_is_kept`: `core=("rag:search_rag", ("crm", a), b)` gives `["rag:search_rag", "crm:a", "custom:b"]`.
  - `test_registry_holds_host_namespace`: `build_local_registry(InMemoryStore(), profile=...)` has `crm:lookup` with source `local`.
  - `test_deferred_pair_loads_by_qualified_name`: `load_tools(["crm:lookup"])` activates it.
  - `test_wildcard_core_entry_covers_host_namespace`: `core=("crm:*",)` with a deferred pair binds it every turn. If wildcards expand before host tools register, fix the order.
  - `test_same_bare_name_in_two_namespaces_both_bound`: `("crm", lookup)` and `("erp", lookup)`, both deferred and loaded, are bound as `crm_lookup` and `erp_lookup`.
  - `test_permission_rule_applies`: `deny: ["crm:*"]` blocks the call through `create_agent` with a scripted model.
  - `test_host_namespace_is_not_trusted_local`: `_has_untrusted_content` gives the same answer for `crm` as for `custom`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite and mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sdk): register host tools under their own namespace`.

### Task 3: Replace a built-in on purpose

**Files:**
- Modify: `spec.py` (`ToolConfig.replace`), `tools/namespaces.py` (`REPLACEABLE`), `profiles/spec_profile.py`, `tools/bootstrap.py` (`build_local_registry`, `register_optional_tool`), `graph/refs_node.py:62-64,103` and its call in `graph/graph.py`, `graph/graph.py:561`, `subagents/orchestrator.py:335-363` (cache key and value)
- Test: `tests/test_sdk_tool_replace.py`

**Interfaces:**
- `ToolConfig.replace: Mapping[str, BaseTool]`, empty by default: built-in qualified name to the host's tool.
- `REPLACEABLE: Mapping[str, frozenset[str]]`: qualified name to argument names; a second set holds the required ones.

| Built-in | Arguments |
|---|---|
| `fs:read_file` | `path`, `offset`, `limit` |
| `fs:grep` | `pattern`, `path`, `glob`, `output_mode`, `case_insensitive` |
| `fs:glob_files` | `pattern`, `path` |
| `fs:git_diff` | `path` |
| `fs_write:write_file` | `path`, `content`, `overwrite` |
| `fs_write:edit_file` | `path`, `old`, `new`, `count` |
| `webfetch:web_fetch` | `url` |
| `websearch:web_search` | `query`, `max_results` |
| `rag:search_rag` | `query` |

Rules:
- The replacement is registered under the built-in's qualified name, so permission rules, modes, the spawn ceiling and hooks treat it as that tool. It must have the same bare name and the same argument names, which plugin hooks translate.
- It changes what runs, not what is offered: a built-in the configuration switches off stays off, and `core` still decides what is bound every turn.
- Not replaceable: discovery, subagent, mode, `ask_user_question` and `request_handoff` tools, because the engine depends on them; memory, which has `MemoryProvider`; `run_shell`, because a replacement would skip the command deny list and the sandbox.
- A subagent runs on a narrowed view of its parent's registry (`subagents/orchestrator.py:347`), so it uses the parent's replacements. A host that swaps `read_file` to isolate the agent isolates its children too. `replace` on an `AgentSpec` that is used as a child has no effect: `create_agent` raises for it, `replace: set it on the parent agent; subagents use the parent's tools`.
- Compiled child graphs are cached per process, and the key has no registry in it (`:335-339`): two agents with different `read_file` tools share one child today. Add `id(registry)` to the key and keep the registry in the cached value, as is done for `secret_store`.
- `graph/graph.py:561` drops `search_rag` when there is no local index. A replaced one stays, and the local reranker is not warmed.
- A missing optional package (F52) does not switch off a replaced built-in; only the configuration does.
- The replacement may not require an argument that is optional in the built-in: `@file` passes only `path`. `expand_refs` calls the tool with no `try` (`graph/refs_node.py:103`), so turn an exception into a redacted `Error: ...` result, as the tool node does.
- Language server diagnostics stay attached to Ziro's own file tools only (`_is_builtin_fs_tool`), because a replacement may not edit local files.
- Messages:
  - `replace: there is no built-in tool 'fs:reed_file'`
  - `replace: 'shell:run_shell' cannot be replaced`
  - `replace: the tool for 'fs:read_file' must be named 'read_file' and take (limit, offset, path)`

- [ ] **Step 1: Write the failing tests**
  - `test_replacement_runs_under_the_builtin_name`: through `create_agent` with a scripted model.
  - `test_rules_and_hooks_see_the_builtin_name`: `deny: ["fs:read_file"]` blocks it; a `fs_write:*` ask rule and a read-only mode apply to a replaced `write_file`; a plugin hook on `Write` gets `file_path`.
  - `test_unknown_unreplaceable_and_mismatched_refused`: the three messages, raised by `ToolConfig(...)`.
  - `test_replaceable_table_matches_the_builtins`: the table equals the real tools' argument names.
  - `test_switched_off_builtin_stays_off`; `test_enabling_a_capability_keeps_the_replacement` (`register_optional_tool`).
  - `test_file_reference_uses_the_replacement`: `@notes.md` calls the host's `read_file`.
  - `test_child_uses_the_parents_replacement`; `test_replace_on_a_child_spec_raises`; `test_two_agents_do_not_share_a_child` (the same child, two `read_file` tools, one process); `test_empty_replace_changes_nothing`.
  - `test_replaced_search_rag_is_bound_without_an_index`; `test_replaced_web_search_needs_no_extra`.
  - `test_replacement_with_an_extra_required_argument_refused`; `test_failing_replacement_does_not_end_the_turn_through_a_reference`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** One helper, `pick(tool, namespace)`, returns the replacement or the tool; both `build_local_registry` and `register_optional_tool` use it. The calls stay `registry.register(pick(t, "fs"), "fs")` with a literal namespace, because `tests/test_reserved_namespaces.py` scans the source for it, and hand the same mapping to `make_expand_refs_node`.
- [ ] **Step 4: Run** the full suite and mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sdk): replace a built-in tool on purpose`.

### Task 4: Docs

**Files:**
- Modify: `apps/docs/reference/sdk.mdx:81-84`; the `ToolConfig` docstring in `spec.py`

- [ ] **Step 1:** Replace the paragraph: a bare tool registers under `custom`; `("crm", lookup)` registers `crm:lookup`; permission rules, `load_tools` and hook matchers use that name. Show one six-line example. State which names are refused, and that a server clashing with an explicit namespace now raises while a server named `custom` is still skipped with a warning.
  Then a section on replacing a built-in: the table, one example, that the host's tool takes over the built-in's own safety checks (staying inside the project folder, size limits, blocked addresses), and that subagents use the same replacements. `@` references still look the path up on the local disk first, and `@image.png` never calls `read_file`.
- [ ] **Step 2:** Run the example as a script with a fake model. Expected: it constructs and lists `crm:lookup`.
- [ ] **Step 3: Commit** `docs(sdk): tool namespaces`.

## Done when

- `create_agent(tools=[("crm", lookup)])` offers the tool, and `deny: ["crm:*"]` blocks it.
- A host tool named like a built-in raises at construction; `replace=` swaps it and keeps its rules.
- All existing SDK tests pass without edits, except the five in `tests/test_ask_in_place.py`.
- #243 is closed by the PR.
