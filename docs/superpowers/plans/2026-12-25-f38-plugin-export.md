# F38 Plugin Export Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `ziro plugin package` writes chosen skills and subagents as a valid Claude Code plugin directory.

**Architecture:** A pure converter for one agent file, a tree writer that builds in a temporary directory and checks the result with the existing importer and validator, and a thin subcommand.

**Tech Stack:** Python 3.11, PyYAML, pytest, mypy. No new dependency.

**Spec:** [2026-12-25-plugin-panel-and-export-design.md](../specs/2026-12-25-plugin-panel-and-export-design.md), sections 1, 2 and 4.

## Global Constraints

- An exported agent always has a non-empty `tools` list.
- Nothing is written outside `--out` and its temporary sibling. On any error neither exists afterwards.
- Every dropped or changed value produces a note.
- The exporter does not start the engine: no torch, no embedder.
- No em-dashes in user-facing text. `uv run mypy .` stays clean.
- Every task ends with `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.

## Review Focus

1. **All of an agent's tools have no counterpart.** Error, not an agent with every tool. Task 1 `test_no_tools_left_is_an_error`.
2. **`fs:*` in an agent.** Becomes `Read`, `Grep`, `Glob`; never `Write`. Task 1 `test_namespace_expands_without_widening`.
3. **A skill folder holds `.env` or a link to the home directory.** Neither is copied. Task 2 `test_secrets_and_links_left_out`.
4. **The output directory has files in it.** Refused, untouched. Task 2 `test_existing_output_untouched`.
5. **A project skill shadows a bundled one.** The project's is exported. Task 2 `test_most_specific_layer_wins`.

---

### Task 1: Convert one agent

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/adapters/export_claude_code.py`
- Modify: `packages/ziro-core/src/ziro/plugins/tool_map.py`, `packages/ziro-core/src/ziro/plugins/model_map.py`
- Test: `tests/test_plugin_export_agent.py`

**Interfaces, produced:**
- `ziro_tools_to_cc(names: Iterable[str]) -> tuple[list[str], list[str]]` in `tool_map.py`: Claude Code names in order without duplicates, and the ziro names that were dropped. Accepts `ns`, `ns:*` and `ns:tool`. A built-in namespace expands to the counterparts of its own tools. `subagent:*` tools are always dropped: `Agent` in a Claude Code subagent starts any agent type, with every tool, while a ziro child never exceeds its parent. `BashOutput` and `KillShell` are dropped too, since Claude Code's tool reference no longer has them.
- `token_to_cc_model(value: str | None) -> str | None` in `model_map.py`: the inverse of `cc_model_to_token`; `planning` gives `opus`.
- `class ExportError(ValueError)`
- `convert_agent(agent_id: str, text: str) -> tuple[str, list[str]]`: file text and notes.

- [ ] **Step 1: Failing tests.**

```python
def test_reviewer_golden():
    out, notes = convert_agent("reviewer", REVIEWER)      # the bundled file
    fm, body = parse_agent_md_text(out)
    assert fm["name"] == "reviewer" and fm["model"] == "opus"
    assert fm["tools"] == ["Read", "Grep", "Glob", "Skill"]
    assert body.startswith("A skeptical, evidence-driven reviewer.")
    assert any("fs:git_diff" in n for n in notes) and any("memory:load_project_memory" in n for n in notes)

def test_namespace_expands_without_widening(): ...        # fs:* -> Read, Grep, Glob; bare "fs" the same
def test_namespaces_key_counts(): ...
def test_denylist_is_subtracted(): ...                    # also a plain string, which ziro reads as one entry
def test_string_tools_is_an_error(): ...                 # ziro reads it as no tools; do not split it
def test_spawn_tools_are_dropped(): ...
def test_plan_mode_drops_write_and_shell(): ...           # permissionMode: plan
def test_no_tools_left_is_an_error(): ...
def test_agent_without_tools_is_an_error(): ...           # neither key present
def test_mcp_tool_kept_with_note(): ...                   # "github:search" -> "mcp__github__search"
def test_mcp_wildcard_keeps_server(): ...                 # "github:*" -> "mcp__github__*", as ziro_to_cc answers; a bare "github" the same, where it answers None
def test_only_mcp_tools_left_is_noted(): ...              # a typo in a namespace also looks like a server
def test_concrete_or_missing_model_is_inherit(): ...
def test_tiers_round_trip(): ...                          # cc_model_to_token(token_to_cc_model(t)) == t
def test_round_budget_is_max_turns(): ...
def test_missing_description_is_an_error(): ...
def test_unknown_keys_are_noted(): ...
def test_description_with_colon_and_newline_survives_yaml(): ...
@pytest.mark.parametrize("agent", BUNDLED_SUBAGENTS)
def test_mapped_back_is_never_wider(agent): ...
```

  For the last test, "wider" is judged per Claude Code tool: every exported name is the counterpart of at least one tool the agent has. `Skill` maps back to two ziro tools, so comparing raw lists would fail.

- [ ] **Step 2:** Run `uv run pytest tests/test_plugin_export_agent.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Build the namespace table from what `ziro_to_cc` answers for the names already in `tool_map.py`; do not start a tool registry. Read `tools`, `namespaces` and `denylist` as `AgentProfile.load_tool_policy` does (`_fm_list` plus the `ToolPolicy` model), and expand both sides to `ns:tool` before subtracting. Claude Code ignores `permissionMode` in a plugin's agents, so with `plan` also drop the counterparts of `fs_write` and `shell`. Every bundled subagent has at least one tool with a counterpart today, so none is an expected error.
- [ ] **Step 4:** PASS, plus the existing tool-map and model-map tests. Full suite, mypy.
- [ ] **Step 5:** Commit `feat(plugins): convert a subagent to a Claude Code agent`.

### Task 2: Write and check the tree

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/adapters/export_claude_code.py`
- Test: `tests/test_plugin_export_tree.py`

**Interfaces, consumed:** `safe_id` and `paths.skill_roots()` to find a skill, `list_skills` (`ziro/core/skills_catalog.py:25`) only for the list of available ids and to recognise a plugin's skill (it leaves out skills with `disable-model-invocation`), `_subagent_md_entries(plugins=False)` (`ziro/core/agent_profiles.py:967`), `check_name`, `validate_plugin_dir`, `import_claude_code`.

**Interfaces, produced:**
- `@dataclass(frozen=True) class ExportResult: path: Path; files: list[str]; notes: list[str]; report: ValidationReport`
- `export_plugin(name: str, *, skills: Sequence[str], agents: Sequence[str], out: Path, version: str = "0.1.0", description: str = "", author: str = "") -> ExportResult`: raises `ExportError`.

- [ ] **Step 1: Failing tests.**

```python
def test_tree_and_manifest(): ...                 # exact file list; plugin.json fields; no empty author
def test_result_imports_with_same_ids(): ...     # skills by payload["skill_id"], agents by name
def test_skill_name_differs_from_folder(): ...   # valid, with a note
def test_model_hidden_skill_is_exported(): ...
def test_every_bundled_subagent_validates(): ...
def test_most_specific_layer_wins(): ...         # project trusted; the source path of every item is noted
def test_unknown_id_lists_available(): ...
def test_plugin_owned_skill_refused(): ...
def test_nothing_selected_refused(): ...
def test_bad_name_refused(): ...                  # check_name errors; a warning becomes a note
def test_existing_output_untouched(): ...         # non-empty dir and plain file; an empty dir is used
def test_secrets_and_links_left_out(): ...        # .env.local, .npmrc, .aws/credentials, key.pem, id_ed25519, ID_RSA, secrets.enc, a file link, a dir link; each noted
def test_output_mode_is_normal(): ...            # not mkdtemp's 0700
def test_failure_leaves_nothing(monkeypatch): ... # the validator reports an error: no out, no temporary dir
def test_ziro_tool_names_in_skill_noted(): ...
def test_bundled_content_noted(): ...
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.** Build in `<tmp>/<name>`, made with `mkdir` inside `tempfile.mkdtemp(dir=out.parent)`, check, then rename that onto `out` (remove an empty `out` first, which Windows needs) and remove `<tmp>`. Copy regular files only. Walk with `os.walk(followlinks=False)`.
- [ ] **Step 4:** PASS, full suite, mypy.
- [ ] **Step 5:** Commit `feat(plugins): write and check an exported plugin`.

### Task 3: The command and its documentation

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`build_parser`, `:630`, and the dispatch), `apps/docs/guides/plugins.mdx`, `apps/docs/reference/plugin-cli.mdx`, `AGENTS.md`, `docs/planning/roadmap.md` (F38 row)
- Test: `tests/test_plugin_package_cli.py`

- [ ] **Step 1: Failing tests.**

```python
def test_package_prints_files_notes_and_result(capsys): ...   # exit 0
def test_error_is_one_line_and_exit_1(capsys): ...
def test_default_out_is_name_in_cwd(tmp_path, monkeypatch): ...
def test_repeated_flags(): ...
def test_output_text_is_escaped(): ...                        # a file name with markup or control characters
def test_does_not_import_torch(): ...                         # subprocess
```

- [ ] **Step 2:** Run. Expected: FAIL. Then implement and run again: PASS.
- [ ] **Step 3: Manual check, recorded in the pull request:** package `reviewer` and one skill, load it in Claude Code with `--plugin-dir`, start the agent, and confirm that its tool list is the exported one.
- [ ] **Step 4:** Docs: the command, the conversion table, and that permission rules do not travel. Run `pnpm --filter @ziro/docs check`, the full suite and mypy.
- [ ] **Step 5:** Commit `feat(cli): ziro plugin package`.
