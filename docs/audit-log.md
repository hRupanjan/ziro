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

The command is parsed to argv with **POSIX** rules in sandbox mode (the container
is Linux) regardless of the host OS, so quotes are stripped correctly; the
launcher template is split with the host's convention.

### Worked example — `researcher_docker` agent

A ready sandbox agent ships in [`app/agents/researcher_docker/`](../app/agents/researcher_docker/):
the same persona as `researcher` but `run_shell` runs inside a Docker container.

1. Build the image (one-time): `docker build -t deepagent-pdf:latest docker/pdf-sandbox`
   (bakes `pypdf` + `reportlab` so the container can run `--network none`).
2. Its [`shell_policy.yaml`](../app/agents/researcher_docker/shell_policy.yaml) uses:
   `sandbox_launcher: "docker run --rm --network none -v {workdir}:/work -w /work {image}"`,
   `sandbox_image: deepagent-pdf:latest`, `confine: true`. The project root mounts
   at `/work`, so relative paths like `tmp/doc.txt` resolve inside the container and
   files written there land back on the host.
3. Run it like any agent:
   `python -m app.cli.chat_once --user u --agent researcher_docker --message "summarize tmp/<file>.pdf into a summary PDF"`.

Verified: identical map-reduce summary output to the host agent, executed in a
Debian container (proven via `cat /etc/os-release` / `hostname`).
