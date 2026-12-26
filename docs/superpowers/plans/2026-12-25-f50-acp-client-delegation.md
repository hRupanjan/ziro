# F50 ACP Client Delegation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** If the owner approves it, `read_file` shows an editor's unsaved buffer to the agent over ACP `fs/read_text_file`, with every existing file check still enforced by ziro.

**Architecture:** One optional callable in the run config. The file tool runs its checks, then asks the callable instead of reading bytes. `ziro-acp` supplies it only when the client advertises the capability and the user turned the setting on. Writes and terminals are not delegated.

**Tech Stack:** Python 3.11, `agent-client-protocol` 1.1, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-acp-front-end-design.md`, section 5.

**The recommended outcome is not to run this plan.** ACP v2 removes the client filesystem and terminal methods (spec section 3). Task 1 decides. Tasks 2 to 4 are written so that a "yes" can start at once.

**Depends on:** F49 merged.

## Global Constraints

- **No code before Task 1 is signed by the owner.**
- Checks run in ziro, on the resolved path, before the client is asked. A refused path is never sent to the client.
- Off by default, ignored in an untrusted project's config, off under `ZIRO_STRICT_SECURITY`.
- `ziro-core` imports no ACP type. The seam is a plain callable.
- Never write stdout or stderr from the graph background thread.
- No em-dashes in user-facing text. `uv run mypy .` clean, no declared `Any` where a concrete type exists. `RunnableConfig` annotated exactly.
- After changing a config model run `ziro schema --write`; `config_doctor` must agree with the loader.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` clean.
- Branch `feat/f50-acp-read-buffers`. Before a push, map `git config user.email` to its gh account and confirm it.

## Review Focus

1. **A denied path leaks to the client.** Test: Task 2 `test_refused_path_never_reaches_override`.
2. **A reply bypasses the size, binary or line limits.** Test: Task 2 `test_override_reply_is_limited`.
3. **An edit silently discards the user's unsaved work.** Test: Task 3 `test_edit_refused_when_buffer_differs`.
4. **A slow or dead client hangs a turn, or an edit lands after the user cancelled.** Tests: Task 2 `test_timeout_reads_disk_and_says_so`, Task 4 `test_cancel_during_edit_check_writes_nothing`.
5. **An untrusted project or the client turns it on.** Test: Task 4 `test_untrusted_layer_cannot_enable`.

### Task 1: Security review gate

**Files:**
- Create: `docs/superpowers/specs/<date>-acp-client-fs-security-review.md`

- [ ] **Step 1: Re-check the protocol.** Read the current published v1 and v2 pages for `fs/read_text_file`. Record the date, whether v2 is stable, and whether the methods are still gone. If v2 is stable and removes them, stop here and recommend closing #206.
- [ ] **Step 2: Measure demand.** Name the editors that advertise `fs.readTextFile` on v1 today, each with its source. With none, stop and recommend closing. The closing note names what v2 offers instead: a client can expose unsaved text through an MCP server in `mcpServers`, which F49 accepts.
- [ ] **Step 3: Answer the twelve questions** of spec 5.2 against the code as it is then: for each, the answer, the `file:line` that enforces it, and the test below that proves it. An answer that differs from the proposed one is marked. Question 4 needs a decision: nothing tells ziro today that it runs inside a sandbox itself. Either define a signal, such as a documented `ZIRO_SANDBOXED=1` set by whoever wraps ziro, or drop the condition and record the risk here.
- [ ] **Step 4: Threat table.** Attacker, action, what stops it, for: a hostile repository, a prompt-injected model, a hostile editor extension, and a client that lies in its reply.
- [ ] **Step 5: Owner decision.** One of `close`, `reads only`, `change the design`, with name and date in the document. Only `reads only` allows Task 2.

### Task 2: The read seam in core

**Files:**
- Modify: `packages/ziro-core/src/ziro/fs/tools.py` (`_read_text`, `:332`), `runtime/runner.py` (`TurnRunner(read_text_override=...)`, set in `_build_config` like `lsp_manager`, `:521`, because the config is rebuilt several times per session)
- Test: `tests/test_fs_read_override.py`

**Interfaces:**
- Produces:

```python
READ_OVERRIDE_KEY = "read_text_override"
@dataclass(frozen=True)
class BufferRead: text: str | None; reason: str = ""; cancelled: bool = False   # text None: use the disk; reason, when set, is shown; cancelled: an edit must not write
# path, purpose, configurable["turn_id"]; must return within its own timeout
ReadTextOverride = Callable[[Path, Literal["read", "edit"], str | None], BufferRead]
def _same_text(disk: bytes, buffer: str) -> bool | None   # drops a BOM, treats CRLF as LF; None: not UTF-8, so not checked
```

- [ ] **Step 1: Failing tests**, using a recording fake in `configurable`:
  - `test_refused_path_never_reaches_override`: deny list, gitignored, escaping the root, a symlink to a denied file, a directory, a missing file and a `tmp://` path; the fake has no calls and the refusal text equals today's.
  - `test_override_gets_resolved_path`.
  - `test_override_reply_is_limited`: a reply over `max_read_bytes` is cut at the same byte count as a disk file; one with a NUL byte gives `[binary file: ...]`; `offset` and `limit` number the lines as for a disk file.
  - `test_timeout_reads_disk_and_says_so`: the fake returns `BufferRead(None, "the editor did not answer")`; the result is the disk text plus `[read from the saved file: the editor did not answer]`.
  - `test_buffer_note`: when the reply differs from the disk, the result ends with `[shown from the editor's unsaved buffer; grep, glob and git see the saved file]`.
  - `test_same_text`: a BOM, CRLF against LF, and a Latin-1 file; no false note on a read.
  - `test_override_survives_config_rebuild`.
  - `test_no_override_is_unchanged`: output is byte-identical to today's for the existing read fixtures.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** The bytes come from the override's text encoded as UTF-8, then follow the existing path from the `max_read_bytes` slice on. No other tool reads the key.
- [ ] **Step 4: Run, expect PASS**, with the existing fs tests unmodified.
- [ ] **Step 5: Commit** `feat(fs): optional read override with every check kept (F50)`

### Task 3: Refuse an edit over unsaved changes

**Files:**
- Modify: `packages/ziro-core/src/ziro/fs/tools.py` (`edit_file` `:710`, `write_file` `:645`)
- Test: `tests/test_fs_read_override.py`

- [ ] **Step 1: Failing tests**
  - `test_edit_refused_when_buffer_differs`: result `[refused: the editor's copy differs from the saved file; save or reload it first: <path>]`; the disk is unchanged.
  - `test_second_edit_before_editor_reloads`: ziro edits a file, the editor still holds the old text, and a second edit works.
  - `test_gitignored_and_tmp_paths_are_not_asked`: the write tools accept both; the editor is never asked about them.
  - `test_overwrite_refused_when_buffer_differs`: the same for `write_file` on an existing file; a new file is written.
  - `test_edit_allowed_when_buffer_matches`, including a CRLF file whose buffer uses LF.
  - `test_edit_when_editor_does_not_answer`: the disk is edited and the result says `[the editor did not answer, so unsaved changes were not checked]`.
  - `test_edit_asks_again_after_a_read_timed_out`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Ask the override at edit time, not from a remembered read, so a buffer changed since is seen. An edit asks even when a read timed out earlier in the turn. One helper, used by both tools, after `_resolve` and before the write. The protocol has no "unsaved" flag, so keep, per session and path, the text ziro last replaced: a buffer equal to it is out of date, not unsaved, and the disk counts.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(fs): do not edit under an editor's unsaved changes (F50)`

### Task 4: The ACP side, the setting and docs

**Files:**
- Modify: `packages/ziro-core/src/ziro/fs/models.py` (`FsConfig`), the untrusted key tables in `core/trust.py`, `config_doctor` if it lists fs keys, generated schemas
- Modify: `packages/ziro-acp/src/ziro_acp/{session,server}.py`, `docs/acp.md`
- Test: `tests/acp/test_read_buffers.py`, `tests/test_config_schemas.py`

**Interfaces:**
- Produces:

```python
# FsConfig
editor_buffers: bool = False   # dropped from an untrusted layer

def make_read_override(conn: Client, session_id: str, loop: asyncio.AbstractEventLoop, *, timeout_s: float = 2.0) -> ReadTextOverride: ...
```

- [ ] **Step 1: Failing tests**
  - `test_wired_only_when_all_true`: the matrix of capability, setting, strict mode and a sandboxed process; the key is present in one cell only.
  - `test_untrusted_layer_cannot_enable`: `editor_buffers: true` from an untrusted project is dropped and the doctor reports it; from a trusted one it applies. Add `"fs": frozenset({"editor_buffers"})` to `DANGEROUS_KEYS` (`core/trust.py:56`).
  - `test_client_error_and_timeout_give_a_reason`, and after a timeout no read asks the client again in that turn; an edit still does.
  - `test_cancel_during_read`: the turn ends `cancelled` and no thread is left waiting.
  - `test_cancel_during_edit_check_writes_nothing`: for a cancelled turn, a closed session and a lost connection.
  - `test_recovered_child_keeps_override`.
  - `test_child_uses_own_policy`: a child whose deny list is wider than its parent's never asks for the path.
  - `test_unsaved_buffer_end_to_end`: the client holds text that differs from the disk; the model's next request contains the buffer text.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** File tools are sync and run off the loop, so the override submits the request with `asyncio.run_coroutine_threadsafe` and waits with the timeout; called on the loop thread, or with a closed loop, it returns `BufferRead(None, "<reason>")` rather than block. A cancelled tool call does not stop its thread, so turn cancel, close and disconnect cancel the open requests, which then return `cancelled=True`. The key and `turn_id` must be passed to children: `child_config` in `run_subagent` is built key by key, and `_run_recovered` adds live keys again by hand from `root_cfg`. Add it to `LIVE_KEYS` (`graph/approvals.py`) and to the pinned set in `tests/test_approval_queue.py`: a callable cannot be written to the spawn record, and without this no child would start.
- [ ] **Step 4: Run, expect PASS.** Run `ziro schema --write`.
- [ ] **Step 5: Re-read the signed review** against the diff and tick each answer in the PR body.
- [ ] **Step 6: Commit** `feat(acp): read unsaved editor buffers, opt-in (F50)`

## Out of scope

`fs/write_text_file`, every `terminal/*` method, and any delegation outside `read_file`.
