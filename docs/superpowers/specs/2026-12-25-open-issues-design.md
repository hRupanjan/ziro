# Open issues: what is still real, and how to close the rest

Status: draft for approval (2026-12-25)
Issues: #126, #137, #175, #176, #177, #181, #183, #184, #185, #242, #243, #244. (#136, #208 and #209 have their own specs.)
Checked against: master `45dd7e01` (after #284 and #285), and again on 2026-12-26 after the F57 stack #289 to #293 merged.
Plans: `2026-12-25-ci-and-tests.md`, `2026-12-25-correctness-followups.md`, `2026-12-25-sdk-tool-namespaces.md`

Paths are relative to `packages/ziro-core/src/ziro/` unless they start with `tests/`, `apps/`, `packages/` or `.github/`.

## 1. Intent

Twelve issues hold about forty separate claims, some fixed since they were written. This spec gives each claim a verdict with evidence, a fix where one is due, and a short list of choices only the owner can make.

## 2. Status

Verdicts: **fixed**, **real**, **decision** (no bug, a choice), **unverified**.

### 2.1 Separate issues

| Issue | Verdict | Evidence |
| --- | --- | --- |
| #137 feature-creation e2e race | fixed, no live run made | The one-shot screen check the issue describes is gone: `assert_tool_ran` polls with `tui-test expect text --timeout` (`tests/e2e/harness.py:284-289`, since #144). Needs one paid run, then close. |
| #175 Windows job | real | `.github/workflows/tests.yml` has `test` (Ubuntu), `sandbox` (Ubuntu, macOS) and `hermetic` (Ubuntu). None runs on Windows. |
| #176 hermetic job on PRs | decision, evidence is in | 60 scheduled runs from 2026-10-25 to 2026-12-24: 59 green, 1 red (2026-10-31, run 41189928056, a killed headless run). 15 sampled December runs each gave 68 passed, 26 skipped, 1 xpassed, in 137 to 232 s. |
| #177 hangup between spawn and `track` | real | `plugins/fetchers.py:349` to `:368` and `:683` to `:696`, `hooks/cc.py:872` to `:879`, `plugins/node_deps.py:749` to `:762`, `plugins/monitors.py:1740`, `tools/mcp_client.py:195` to `:198`. `sandbox/backends/srt.py:92` never calls `track`. |
| #181 wall-clock and sleep tests | real | About 45 upper-bound assertions on elapsed time outside e2e and evals, the tightest at 0.5 s (`tests/test_lsp_server.py:257`, `:691`; `tests/test_lsp_tools.py:470`). Ten or more liveness checks count a zombie as alive. |
| #183 trust hash not cached on Windows | decision | `core/trust.py:613` returns no change stamp on Windows, so "trusted" is never served from cache there. Section 5.6. |
| #184 blocklist stricter than Claude Code | decision, undocumented | `plugins/cc_settings.py:382-436`: an entry with no ref or path blocks every ref and path. `apps/docs` never mentions the setting. |
| #185 flows never exercised live | partly changed | `pyright` is installed on the dev machine now, so a real language server test can be written. Live stdio MCP, long monitor runs, Windows consoles and paid e2e in CI remain unexercised. |
| #126 `@` references on Gemini 3 | unverified | `graph/refs_node.py:105-114` adds a synthetic tool round with no thought signature. Section 5.5. |
| #243 SDK tool namespaces | real | Every host tool lands in `custom` (`profiles/spec_profile.py:155-179`). |

### 2.2 #242, owner decisions

| Item | Verdict | Evidence |
| --- | --- | --- |
| Shell key beats a home's own key (#230) | fixed, plus a decision | F57 stopped exporting stored keys to the process, and #293 gave `run_shell` and MCP servers only granted secrets. A key exported in the shell still wins, by design. |
| What a fork can read (#233) | decision | `subagents/orchestrator.py:518-524` reads ledger run ids only; background runs never write the ledger. |
| Keyless custom providers (#230) | real, documented | `subagents/routes.py:45-65` needs a key; `apps/docs/guides/providers.mdx:164-166` tells users to set a placeholder. |
| Untrusted tier pins (#236) | code and spec disagree | `load_models_config` in `core/config.py` ignores every untrusted tier. `2026-10-28-subagent-routes-design.md` section 4.5 keeps a listed model. |

### 2.3 #244, small items

| Item | Verdict | Evidence |
| --- | --- | --- |
| macOS tests of env, scratch and media | real, now cheap | The `sandbox` job already has a macOS runner. |
| Live route on direct Anthropic; `tui.log` callback `KeyError` | unverified | The first needs a funded account. The second was not reproduced. |
| Legacy media deletion rule | decision (a date) | `io/media_store.py:54-79`, marked as a shortcut. |
| #228 `load_resources_config` unused | real | `core/resources.py:139`; its only user is `tests/test_settings_reader.py:151`. |
| #228 trust hashed twice per child lookup | real | `_project_trust_key` (`subagents/orchestrator.py:174-183`) calls `is_trusted`, which hashes, then `config_hash`. |
| #229 offered name changes with what is loaded | real | `graph/nodes.py:77-99`: the clash is computed over loaded tools only. |
| #229 renamed tool dropped silently | real | `out.setdefault(...)` at `graph/nodes.py:98`. |
| #229 "not found" for an ambiguous name | real | `tools/registry.py:155-160` returns `None` for both; `tools/meta_tools.py:111`. |
| #229 `gh:*` never matches in `hooks.yaml` | real | `hooks/registry.py:41` matches the raw name (code subscribers already match the qualified one); `hooks/models.py:128` promises `namespace:*`. |
| #230 plugin keyring shared across homes | fixed | #289 added a home id to the account; #292 moved it to the CLI store. |
| #230 other `ZIRO_HOME` inside the workspace is readable | partly fixed | F57 denies the secret files by name, and homes named `.ziro-*`. Other files of a home with an arbitrary name stay readable. |
| #231 grandchild pin; queued child after revoke | decision | Documented at `subagents/orchestrator.py:977-978` and `:1004`. |
| #232 `~` misses a symlinked home | real | `tools/system_info.py:59`. |
| #232 unreadable `cache_salt` is silent | real | `llm/adapter.py:130-131`. |
| #232 `escape_env` passes tab, NUL and ESC | real | `context/render.py:28`. |
| #234 fork races delete | real | `memory/checkpointer.py:262` reads forks before the index entry goes at `:275`; `fork_entry` writes a blank entry when the source is missing. |
| #234 Windows lock gives up | real, from code | `state/fileio.py:188`: `LK_LOCK` stops after about 10 s, the error is swallowed, and the write runs unlocked. |
| #234 old transcripts kept | decision, by design | An untagged run may belong to another project. |
| #235 `bash` through WSL with no distro | real, from code | `tools/shell.py:82-83`. |
| #235 Windows 11 shown as 10 | real, from code | `context/env.py:84` and `tools/system_info.py:50` use `platform.release()`. |
| #236 shared `ModelsConfig` holds mutable dicts | latent | `core/config.py:181`. No caller mutates it. |
| #236 colon in a server name gets plugin wording | real, cosmetic | `tools/namespaces.py:19-26`. |
| #237 background shells across the upgrade | decision | One-time effect of a past upgrade. |
| #238 tests leave temp folders | real | 10,691 folders in one developer's scratch root, and 20 leftover `ziro-git-home-*`. `tests/conftest.py` isolates `ZIRO_HOME` but not the temp root. |
| #238 empty workspace folders stay | real | `gc_sweep` (`fs/scratch.py:81-102`) removes thread folders only. |
| #238 squatted scratch root | real | `core/paths.py:228-261` logs a warning the user never sees. |
| #238 Windows ACL | decision | `%TEMP%` is per user already. |
| #239 job media never removed | real | `queue/worker.py:156` makes `job::` threads; nothing in `queue/` clears their media. `result_ttl_days` (`queue/models.py:88`), which should reap finished rows after 7 days, is read by no code. |
| Found here: job list stops at ten | real | `JobRegistry.list` (`queue/worker.py:90-91`) uses the store's default limit of 10, newest first, so `recover` can miss queued jobs. REJECTED rows get no finish time (`:71`). |
| #239 unindexed SDK thread collision | decision | Documented shortcut in `io/media_store.py:58-60`. |

### 2.4 Stale claims in the issue text

- #176 says the job "has never run on a real runner". It has run nightly for two months.
- #137 names a check that no longer exists, and calls the tool `shell-use`; it is `tui-test`.
- #177's list of paths omits the `srt` probe, which came later with #284.
- #126 mentions native Gemini. Ziro has no native Gemini provider; only OpenRouter or a custom OpenAI-style endpoint can reach it.
- #185 says no language server is installed. `pyright` is.

## 3. Requirements

1. Each real item gets a fix with a test that fails first, or a recorded decision to leave it.
2. Windows and macOS code paths run in CI on a real runner before their issue closes.
3. A test never fails because the runner is slow. Where time is the behaviour, the bound is far below the hang it guards and far above a slow run.
4. A signal at any point after a child starts leaves no child behind.
5. A host tool can state its namespace, and a wrong one fails at construction with a message naming the fix.
6. Existing SDK calls, tool names, and hook matchers that work today keep working.

## 4. Non-goals and anti-goals

Non-goals: a Gemini provider, paid e2e in CI, a Windows sandbox, caching trust on Windows, caching prompts (#209).

This work has failed if:

- a security default is loosened to make a test or a benchmark pass;
- a timing test is "fixed" by a longer sleep or an automatic rerun;
- signals are blocked with `pthread_sigmask` around a spawn: the child inherits the mask;
- the Windows job is required while red, so people learn to ignore it;
- a hook that matched by bare name stops matching.

## 5. Design

### 5.1 Approaches for the group

| Approach | For | Against |
| --- | --- | --- |
| **A. Three plans by risk: CI and tests, correctness, SDK (recommended)** | CI first gives the later fixes a Windows and macOS runner to prove themselves on | Three branches |
| B. One PR per issue | Small reviews | #244 alone is about 20 tiny PRs, several in the same files |
| C. One sweep PR | One review | Mixes signal handling with doc edits; hard to revert |

### 5.2 CI

- **Hermetic job (#176):** runs on PRs too. Install `tui-test` the way `.devcontainer/Dockerfile:14-30` does, a pinned release with a checked hash, so the 26 skipped TUI tests run. They have never run on a runner, so they get their own advisory step first.
- **Windows job (#175):** `windows-latest`, `pytest tests -m "not e2e"`, without e2e, evals and coverage. Advisory (`continue-on-error`) until ten runs in a row are green, then required, once the repo is public or on a paid plan (GitHub offers no required checks here before that). Minutes cost more on Windows while the repo is private; #286 prepares it to go public.
- **macOS:** the existing `sandbox` macOS leg also runs the env, scratch and media tests.

### 5.3 Tests (#181)

Two kinds of timing test, two fixes. A complexity guard counts operations instead of seconds. A bounded-wait test keeps a bound, set well under the injected hang (for example a 60 s hang and a 20 s bound). One shared `alive(pid)` helper treats a zombie as gone; it exists at `tests/test_integration_fix_processes.py:27-40`.

### 5.4 Spawn and track (#177)

| Approach | For | Against |
| --- | --- | --- |
| **A. `proctree.spawning()` around spawn and `track`; the handler waits or defers (recommended)** | No child-visible change; one helper for every site | The signal handler gains one branch |
| B. Block signals during the spawn | Short | The child inherits the mask; no effect on other threads |
| C. Parent-death signal in the child | Kernel does it | Linux only, needs `preexec_fn`, tied to the spawning thread |

The handler can interrupt the thread that is spawning, or run while another thread spawns. In the first case it records the signal and returns; leaving `spawning()` sends it again. In the second it marks the session cancelled, waits up to 1 s for spawns in flight (their `track` then kills the child), and continues. The wait is bounded, so a stuck spawn cannot block exit.

### 5.5 Gemini 3 (#126)

Google documents a 400 error when the first function call of a step in the current turn has no signature. Ziro keeps no `reasoning_details` in `llm/` or `graph/`, so an ordinary second tool round has the same gap as a reference. One live run of each answers it:

- both work: remove the warning at `apps/docs/interfaces/file-references.mdx:102-108`;
- only the reference fails: use the existing inline form (`REF_INLINE`) for those models;
- both fail: file a new issue for signatures, since the fault is larger than references. The placeholder signature that #126 mentions is weighed there: it would have to cover every tool round, not only references.

### 5.6 Trust on Windows (#183)

The issue measured 763 ms against 56 ms for a warm check. Two ways to cache were examined. NTFS `ChangeTime` can be set by the file's owner, so a forged tree could look unchanged. The per-file USN does not move for repeated writes through a handle that stays open. Neither is safe for a "trusted" verdict. Keep hashing and document the cost.

### 5.7 SDK namespaces (#243)

| Approach | For | Against |
| --- | --- | --- |
| **A. `(namespace, tool)` pairs in `core` and `deferred` (recommended)** | Fits the tuples there now and the pairs `extra_tool_entries` already returns | Repeats the name per tool |
| B. A mapping of namespace to tools | Less repetition | A second shape beside the tuple; loses order against string entries |
| C. An attribute on the tool | No signature change | Hidden state on a shared object |

A bare tool stays in `custom`. A namespace must match `[A-Za-z0-9_-]+`, since a clashing tool is offered as `namespace_tool`. Built-in namespaces, a duplicate `(namespace, name)`, and a namespace that is also an `mcp_servers` key raise `ValueError`. So do two core tools with one bare name, and a host tool named like a built-in (a deferred tool in its own namespace may share the name). Today such a core tool silently replaces the built-in and escapes its rules: a host `run_shell` is allowed by default where the built-in is denied. All of this is raised when the agent is constructed. Trust is unchanged: host namespaces are treated as `custom` is now.

**Replacing a built-in (owner decision, 2026-12-26).** `ToolConfig(replace={"fs:read_file": tool})` swaps the implementation of a file, web or `search_rag` tool. The replacement keeps the built-in's qualified name, bare name and argument names, so permissions, modes and hooks still apply. Subagents use their parent's replacements. Discovery, subagent, mode, prompt, memory and shell tools cannot be replaced.

### 5.8 Smaller fixes

Each is described in its task in the correctness plan. Three change visible behaviour. Finished jobs are deleted after `result_ttl_days`, as the setting already says. Tool name clashes are computed over the whole registry, so a name does not change when another tool loads. When a new clash does rename a tool, a call under its old bare name still runs if exactly one active tool has that name, gated on its qualified name. `hooks.yaml` matchers match either the bare or the qualified name, so old matchers keep working and `gh:*` starts to.

## 6. Tests

- Spawn: a signal delivered in the main thread and with a worker mid-spawn leaves no child, for each wrapped site.
- Races: fork against delete in both orders, with no index entry pointing at missing media.
- Names: the bound name of a tool is the same before and after a clashing tool loads, and a call under an old bare name resolves among active tools only.
- Jobs: with more than ten rows, all are listed, recovered and, when old, reaped, including REJECTED ones.
- SDK: every rejected namespace and name, the unchanged `custom` default, and a replacement under the built-in's rules.
- CI: a deliberate failure on a scratch branch turns the Windows and hermetic jobs red.

## 7. Decisions for the owner

| # | Question | Recommended default |
| --- | --- | --- |
| 1 | Run the hermetic job on PRs? | Yes; required except the new TUI step until that is green for ten runs |
| 2 | Windows job: required or advisory? | Advisory, then required after ten green runs in a row |
| 3 | Paid e2e in CI? | No. Keep it manual |
| 4 | Exported key beats a home's stored key? | Keep, and document |
| 5 | May a fork read background runs? | No; keep ledger ids only |
| 6 | A `keyless: true` field for custom providers? | No; keep the documented placeholder |
| 7 | Untrusted tier pins: change code or spec? | Change the spec; the code is stricter |
| 8 | Cache trust on Windows? | No; document the cost and close #183 |
| 9 | Keep the stricter blocklist? | Yes; document it and close #184 |
| 10 | When to drop the legacy media rule? | The first release after 2027-03-01 |
| 11 | #231, #234 transcripts, #237, #238 ACL, #239 SDK collision | Leave as they are |
| 12 | Start honouring `result_ttl_days`, which deletes finished jobs after 7 days? | Yes, with a release note |
| 13 | Who makes the paid runs for #137 and #126? | The owner, once each |

## 8. Dependencies

- The name-clash change touches `bound_tools`, which #209 also depends on. Land it first: stable names help caching.
- Making the Windows job required is cheaper after #286.
- The F57 stack has merged, so its items in #242 and #244 can be ticked.

## 9. Not verified

No Windows or macOS behaviour was run; those rows come from reading the code. No live model call was made. Whether paid keys exist as CI secrets could not be read (HTTP 403).
