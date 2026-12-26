# Roadmap delivery: what is left, in what order

Status: draft for approval (2026-12-25), checked again on 2026-12-26 against master
at `e936a1db`, the open PRs and every open issue. Specs and plans were compared
with the code and with each other. On the same day every plan had a review by an
independent reader, and its findings are worked in.

This is the index for the remaining roadmap. Each row links a spec and a plan;
those hold the detail. `ROADMAP.md` gains only a short F60 entry here. #286
moves that file to `docs/planning/roadmap.md`, so whichever PR merges second carries
the entry over; the order below should go there too.

## 1. Where the open PRs stand

Wave 0 is done: the F57 secret store (#289, #291, #292, #293), the capability fix
(#255) and the dependency bumps (#252, #288, #290, #295) have merged. One PR is left
besides this one.

| PR | What | Do |
|---|---|---|
| [#286](https://github.com/hRupanjan/ziro/pull/286) | Public release docs, new `ROADMAP.md` | Merge after this one, when the owner is ready to go public. First carry the F60 entry over to `docs/planning/roadmap.md`, and take F45, F57 and F58 out of the new roadmap's upcoming lists: they have shipped |

F57 needs no spec or plan here: its four design documents are on master.

## 2. Issues that can close

#193 (F45), #196 (F57) and #197 (F58) are closed.

| Issue | Why |
|---|---|
| [#137](https://github.com/hRupanjan/ziro/issues/137) | The missing wait was added in #144. Close after one paid run passes |
| [#183](https://github.com/hRupanjan/ziro/issues/183), [#184](https://github.com/hRupanjan/ziro/issues/184) | Owner decisions with a documentation change |
| [#206](https://github.com/hRupanjan/ziro/issues/206) F50 | If the owner agrees not to build it (section 5) |

## 3. Every remaining item

| Item | Issue | Spec | Plan |
|---|---|---|---|
| F47 steering | [#194](https://github.com/hRupanjan/ziro/issues/194) | [spec](../specs/2026-11-15-subagent-steering-design.md) | [plan](2026-12-25-f47-subagent-steering.md) |
| F51 classifier | [#195](https://github.com/hRupanjan/ziro/issues/195) | [spec](../specs/2026-09-18-action-classifier-design.md) | [plan](2026-12-25-f51-action-classifier.md) |
| F55 scheduler | [#198](https://github.com/hRupanjan/ziro/issues/198) | [spec](../specs/2026-12-25-scheduler-design.md) | [plan](2026-12-25-f55-scheduler.md) |
| F49 ACP front-end | [#199](https://github.com/hRupanjan/ziro/issues/199) | [spec](../specs/2026-12-25-acp-front-end-design.md) | [plan](2026-12-25-f49-acp-front-end.md) |
| F50 ACP delegation | [#206](https://github.com/hRupanjan/ziro/issues/206) | [same spec, section 5](../specs/2026-12-25-acp-front-end-design.md) | [plan](2026-12-25-f50-acp-client-delegation.md) |
| F56 external harnesses | [#200](https://github.com/hRupanjan/ziro/issues/200) | [spec](../specs/2026-12-25-harness-children-design.md) | [plan](2026-12-25-f56-harness-children.md) |
| F52 modular install, #136 | [#201](https://github.com/hRupanjan/ziro/issues/201), [#136](https://github.com/hRupanjan/ziro/issues/136) | [spec](../specs/2026-12-25-modular-install-design.md) | [plan](2026-12-25-f52-modular-install.md) |
| F53 sandbox, stages 1 to 7 | [#202](https://github.com/hRupanjan/ziro/issues/202) | [spec](../specs/2026-11-15-sandbox-followups-design.md) | [stages 2 and 3](2026-12-25-f53-stage2-3-install-usability.md), [stage 1](2026-12-25-f53-stage1-other-spawners.md), [stages 4 to 7](2026-12-25-f53-later-stages.md) |
| F37 plugin panel | [#203](https://github.com/hRupanjan/ziro/issues/203) | [spec](../specs/2026-12-25-plugin-panel-and-export-design.md) | [plan](2026-12-25-f37-plugin-panel.md) |
| F38 plugin export | [#204](https://github.com/hRupanjan/ziro/issues/204) | [same spec](../specs/2026-12-25-plugin-panel-and-export-design.md) | [plan](2026-12-25-f38-plugin-export.md) |
| F46 dynamic subagents | [#205](https://github.com/hRupanjan/ziro/issues/205) | [spec](../specs/2026-12-25-dynamic-subagents-design.md) | [plan](2026-12-25-f46-dynamic-subagents.md) |
| F19d binaries | [#207](https://github.com/hRupanjan/ziro/issues/207) | [spec](../specs/2026-12-25-standalone-binaries-design.md) | [plan](2026-12-25-f19d-standalone-binaries.md) |
| F59 agent teams | [#259](https://github.com/hRupanjan/ziro/issues/259) | [spec](../specs/2026-12-25-agent-teams-design.md) | [plan](2026-12-25-f59-agent-teams.md) |
| **F60 programmatic tool calling** (new) | [#296](https://github.com/hRupanjan/ziro/issues/296) | [spec](../specs/2026-12-25-programmatic-tool-calling-design.md) | [plan](2026-12-25-f60-programmatic-tool-calling.md) |
| Prompt caching | [#208](https://github.com/hRupanjan/ziro/issues/208), [#209](https://github.com/hRupanjan/ziro/issues/209) | [spec](../specs/2026-12-25-prompt-caching-design.md) | [plan](2026-12-25-prompt-caching.md) |
| CI and tests | [#137](https://github.com/hRupanjan/ziro/issues/137), [#175](https://github.com/hRupanjan/ziro/issues/175), [#176](https://github.com/hRupanjan/ziro/issues/176), [#181](https://github.com/hRupanjan/ziro/issues/181), [#185](https://github.com/hRupanjan/ziro/issues/185) | [spec](../specs/2026-12-25-open-issues-design.md) | [plan](2026-12-25-ci-and-tests.md) |
| Correctness follow-ups | [#126](https://github.com/hRupanjan/ziro/issues/126), [#177](https://github.com/hRupanjan/ziro/issues/177), [#183](https://github.com/hRupanjan/ziro/issues/183), [#184](https://github.com/hRupanjan/ziro/issues/184), [#242](https://github.com/hRupanjan/ziro/issues/242), [#244](https://github.com/hRupanjan/ziro/issues/244) | [same spec](../specs/2026-12-25-open-issues-design.md) | [plan](2026-12-25-correctness-followups.md) |
| SDK tool namespaces, replaceable built-ins | [#243](https://github.com/hRupanjan/ziro/issues/243) | [same spec](../specs/2026-12-25-open-issues-design.md) | [plan](2026-12-25-sdk-tool-namespaces.md) |
| Local guardrails | [#297](https://github.com/hRupanjan/ziro/issues/297) | [spec](../specs/2026-11-15-guardrails-local-design.md) | [plan](2026-11-16-guardrails-local.md) (2026-11-16, line references refreshed) |

[#299](https://github.com/hRupanjan/ziro/issues/299) (another ziro as a child, split from F56) has no plan yet. It needs F49 and F56.

## 4. Order

Items inside a wave can run side by side, except where section 4.1 puts them in
one lane.

| Wave | Items | Why here |
|---|---|---|
| 1 | CI and tests; correctness follow-ups; F52 Tasks 1 and 2 | The Windows job catches regressions in all later work. F52 Task 2 fixes `ziro upgrade` dropping add-ons |
| 2 | Prompt caching, then local guardrails; F47 stage 1; F53 stages 2 and 3 | Caching saves money on every Claude turn. Guardrails rewrites the same model calls, so it wraps the finished version. F47 and the sandbox unblock wave 3 |
| 3 | F60, then F55, then F51; SDK namespaces; F53 stage 1; F37, then F38; F52 Tasks 3 to 9 | F60 pulls the tool checks into one shared path, so F55 and F51 add theirs once. F55 Tasks 1 and 2 need not wait |
| 4 | F46; F49; F56; F59; F19d | F46 is one more function inside F60's tool. F59 needs F47 stage 1; F19d needs #286 and F52 Task 2 |
| Later | F47 stage 2; F53 stages 4 to 7; native tool search (#209 phase 2) | Each waits on an outside fact or a gate named in its spec |

Two feasibility checks are cheap and can kill or reshape a wave 4 item, so run
them in wave 1: **F56 Task 1** (do real harnesses run inside `srt`?) and
**F60 Task 1** (does the script runtime pass on all three platforms, and do models
write working code for it? It also covers F46).

### 4.1 Lanes: files that several plans edit

Work in one lane lands one PR at a time, in this order. The rest can overlap.

| File | Order |
|---|---|
| `graph/nodes.py`, later `graph/tool_call.py` | correctness Task 4, prompt caching, guardrails, F47, F60, F55 Task 3, F51, F46, F49 |
| `subagents/orchestrator.py` | correctness Task 8, guardrails, F47, F53 stage 3, F60, SDK `replace`, F51, F52 Task 8, F46, F56, F50 if built, F59 |
| `runtime/runner.py` | guardrails, F60, F53 stage 1, F49, F56, F50 if built, F59 |
| `graph/graph.py` | correctness Task 9, guardrails, F60, SDK `replace`, F51, F52, F46, F59 |
| `graph/interrupts.py` | guardrails, F53 stage 3, F60 |
| `tui/app.py`, `ziro_cli/main.py` | guardrails, F47, F60, F37, F55, F49, F56 Task 2, F59 |
| `core/trust.py` | correctness Task 8, F60, F55, F51, F46, F56, F59 |
| `permissions/` | F60, F55 Task 3, F59 |
| `queue/worker.py` | correctness Task 7, guardrails, F53 stage 1, F55 Task 6 |
| `tools/mcp_client.py` | correctness Task 1, F53 stage 1 |
| `cli/upgrade.py` | F52 Task 2, F60 Task 3, F49 Task 8, F56 Task 5, F19d Task 3 |
| `.github/workflows/tests.yml` | CI Tasks 5 to 7, F53 stage 2, F52 Task 4, F49 |

Other shared files (`core/config.py`, `config_doctor/`, the schemas, `tools/namespaces.py`,
`tools/bootstrap.py`, both `pyproject.toml` files) take small additions. Rebase and
regenerate; they need no lane.

### 4.2 Contracts between features

- **Correctness Task 4 before prompt caching.** Tool names must stop changing
  between turns, or the cached prefix breaks anyway.
- **F47 then F56 then F59.** F47 stage 1 supplies `SteerInbox` to F59. Whichever
  of F47, F56 and F59 lands later refuses harness children in steering and in
  `spawn_teammate`.
- **F55 and F57.** F55 dispatches `ziro schedule run` before the CLI installs its
  secret store, and its service entry carries `ZIRO_SECRETS_KEY_SOURCE` and
  `ZIRO_SECRET_STORES`.
- **Prompt caching before guardrails.** Guardrails keeps what caching added to the
  model call.
- **Guardrails and F60.** Guardrails checks tool arguments in the agent node. F60
  runs the same check for calls made inside a script. Guardrails adds the `custom`
  stream mode; F60 reuses it.
- **Prompt caching and F60.** At the hard budget `run_code` stays in the tool list
  and cannot be called.
- **F60, then F55, then F51.** F60 moves the tool gate to `judge` in
  `graph/tool_call.py`. F55 adds `_Gate.one_shot` there and F51 reuses it. Each adds
  its row to the test that script approval still asks.
- **F60 and F46.** F60 owns `run_code`, the runtime and the `ziro[code]` extra. F46
  adds `task()` to it.
- **F60 and F57.** Secrets are redacted before a result reaches the code, with the
  redactor the tool node already holds.
- **F52 with F60 and F56.** Each adds its extra to F52's probe table, or
  `ziro upgrade` drops it.
- **F52 and SDK `replace`.** A built-in that the host replaced stays available when
  the package behind the original is not installed.
- **F60 and F51.** Approval per script does not cover what the classifier wants to
  ask about: F51 judges those calls too.
- **F55 and modes.** No mode lifts the question before a schedule is made, since an
  untrusted project can define modes. Only `permissions.allow` does.
- **F56 and F59.** Both end their children before the session does, within a time
  limit, in the same teardown.
- **F53 stage 1 and F56.** Stage 1 adds a test that classifies every place that
  starts a process. F56 adds its own.
- **F49 and F60.** F60 moves the permission code that F49's `allow_once` changes.
- **F49 and F59.** Both edit the session teardown. Teams are refused in `ziro-acp`.
- **F49 and F57.** Core reads keys only through its `SecretStore` protocol. The
  encrypted store stays in the `ziro` package, which publishes it as an entry point;
  `ziro-acp` loads it by name. Core does not change.

## 5. Decisions that change this order

Every spec ends with its own decision table and a recommended default. These
are the ones that change what gets built or when:

| # | Decision | Recommended |
|---|---|---|
| 1 | Build F50? | No. The ACP v2 preview removes the calls it depends on. Close #206 |
| 2 | F51 ships `off` or in `log`? | `off`. `log` sends every risky call to a paid model |
| 3 | F52: which package gets lean? | `ziro-core` only; `pip install ziro` stays full |
| 4 | F56 on Windows? | Not until Windows has a sandbox backend |
| 5 | Delete finished background jobs after `result_ttl_days` (7)? | Yes, with a release note. The setting exists today and does nothing |
| 6 | Pull F38 and F46 out of the backlog? | F38 yes, after F37. F46 yes, after F60: it is small once `run_code` exists |
| 7 | F60: how is it offered? | **Decided 2026-12-25:** optional and off by default. Approval per call or per script is a setting |
| 8 | Prompt caching or guardrails first? | **Decided 2026-12-26:** caching |
| 9 | Keys for ACP users? | **Decided 2026-12-26:** through core's `SecretStore` protocol; the store never moves to core |
| 10 | SDK tool named like a built-in? | **Decided 2026-12-26:** an error when the agent is constructed. `replace=` swaps a file, web or `search_rag` tool on purpose |
| 11 | Another ziro as a child? | **Decided 2026-12-26:** not in F56; #299 |
| 12 | F56: which settings and sign-in does a harness use? | **Decided 2026-12-26:** the user's current ones or a named profile, any number per harness. The harness's own program signs in, as in T3 Code |
| 13 | F49: an editor opens a subfolder of a project. Which workspace? | **Decided 2026-12-26:** the project, as in the CLI (ACP spec, decision 8). A subfolder does not become a workspace |

## 6. Before building any item

1. The owner approves its spec and its decision table.
2. Recheck the plan's line references if its wave starts well after this date.
3. One branch per PR named in the plan. Lanes in 4.1 decide what may overlap.
4. Security review before merge: F53 stage 1, F56, F59, F60, and F50 if built.
