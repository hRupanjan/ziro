# Shell Audit Log (F10)

Every `run_shell` invocation is audited by two F01 hooks wired declaratively in an
agent's `hooks.yaml` — no graph change, they ride the `pre_tool` / `post_tool`
points that already wrap every tool call.

```yaml
# app/agents/<id>/hooks.yaml
hooks:
  - name: shell-audit-intent
    event: pre_tool
    matcher: "*run_shell"   # model calls it unqualified; suffix-glob also catches shell:run_shell
    python: app.tools.shell_audit:log_intent
  - name: shell-audit-outcome
    event: post_tool
    matcher: "*run_shell"
    python: app.tools.shell_audit:log_outcome
```

Both callables return `None` (allow) — they record, they never gate. The gate is
the F06 permission layer + `ShellGate`.

## Sink

- **Dev (no `DATABASE_URL`)** — append-only JSON lines at
  [`data/audit/shell-audit.jsonl`](../data/audit/shell-audit.jsonl).
- **Prod (`DATABASE_URL` set)** — the same record is ALSO inserted into an
  append-only `tool_audit` table (`id, ts, phase, record JSONB`), created on first
  use. Best-effort: a DB hiccup degrades to the JSONL line, never a failed turn.

## Schema

`pre_tool` (intent):

```json
{"ts": "...", "phase": "intent", "tool": "run_shell",
 "command": "echo hi", "cwd": null,
 "user_id": "u", "agent_id": "researcher", "thread_id": "t"}
```

`post_tool` (outcome):

```json
{"ts": "...", "phase": "outcome", "tool": "run_shell",
 "command": "echo hi", "outcome": "ran", "exit_code": 0,
 "bytes_out": 18, "truncated": false,
 "user_id": "u", "agent_id": "researcher", "thread_id": "t"}
```

`outcome` ∈ `ran | blocked | timeout | error`. A blocked / timed-out / errored
command is logged with the same fidelity as a success — denied attempts are the
most security-relevant records.

## Sandbox launcher templates (F10 `mode: sandbox`)

When `shell_policy.yaml` sets `mode: sandbox`, the executor prepends a
`sandbox_launcher` template (with `{workdir}` / `{cwd}` / `{image}` interpolated)
to the parsed argv and runs via `create_subprocess_exec`. Recommended templates:

- **Container (strongest portable):**
  `docker run --rm --network none -v {workdir}:{workdir} -w {cwd} --read-only --pids-limit 256 --memory 512m --cpus 1 --cap-drop ALL {image}`
- **WSL2 (lighter, weaker isolation):** `wsl -e bash -lc`
- **nsjail / bubblewrap (Linux):** namespace + seccomp jail.

Set `confine: true` in sandbox mode. The gate, audit hooks, and tool body are
unchanged across the host↔sandbox swap — only the executor differs.
