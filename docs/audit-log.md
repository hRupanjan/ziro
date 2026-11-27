# Shell Audit Log (F10)

Every `run_shell` invocation is audited by two F01 hooks wired declaratively in an
agent's `hooks.yaml` — no graph change, they ride the `pre_tool` / `post_tool`
points that already wrap every tool call.

```yaml
# ziro/agents/<id>/hooks.yaml
hooks:
  - name: shell-audit-intent
    event: pre_tool
    matcher: "*run_shell"   # model calls it unqualified; suffix-glob also catches shell:run_shell
    python: ziro.tools.shell_audit:log_intent
  - name: shell-audit-outcome
    event: post_tool
    matcher: "*run_shell"
    python: ziro.tools.shell_audit:log_outcome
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
 "command": "echo hi", "cwd": null, "sandbox": "srt",
 "user_id": "u", "agent_id": "researcher", "thread_id": "t"}
```

`post_tool` (outcome):

```json
{"ts": "...", "phase": "outcome", "tool": "run_shell",
 "command": "echo hi", "outcome": "ran", "exit_code": 0,
 "bytes_out": 18, "truncated": false, "sandbox": "srt",
 "user_id": "u", "agent_id": "researcher", "thread_id": "t"}
```

`sandbox` is the resolved backend (`srt`, `template`) or `null` in host mode
(F53). `template` names the F10 launcher backend, which applies no `sandbox:`
policy; `srt` applies it. `outcome` ∈
`ran | blocked | timeout | error | sandbox_unavailable`. A blocked / timed-out /
errored command is logged with the same fidelity as a success: denied attempts
are the most security-relevant records. In sandbox mode a backend that cannot
run the command is `sandbox_unavailable`: the command never ran and never fell
back to the host.

## Sandbox launcher templates (F10 `mode: sandbox`)

The `template` backend is today's launcher: when `shell.sandbox_launcher` is set
(and `sandbox.backend` is `null` or `template`), the executor prepends that
template (with `{workdir}` / `{cwd}` / `{image}` interpolated) to the parsed argv
and runs via `create_subprocess_exec`. Any other `sandbox:` key is not applied;
the doctor warns when one is set. The default `srt` backend replaces this
launcher entirely (F53). Recommended templates:

- **Container (strongest portable):**
  `docker run --rm --network none -v {workdir}:{workdir} -w {cwd} --read-only --pids-limit 256 --memory 512m --cpus 1 --cap-drop ALL {image}`
- **WSL2 (lighter, weaker isolation):** `wsl -e bash -lc`
- **nsjail / bubblewrap (Linux):** namespace + seccomp jail.

Set `confine: true` in sandbox mode. The gate, audit hooks, and tool body are
unchanged across the host↔sandbox swap — only the executor differs.

The command is parsed to argv with **POSIX** rules in sandbox mode (the container
is Linux) regardless of the host OS, so quotes are stripped correctly; the
launcher template is split with the host's convention.

### Worked example — a PDF sandbox agent

To run an agent's `run_shell` inside a Docker container instead of on the host:

1. Build the image (one-time): `docker build -t ziro-pdf:latest docker/pdf-sandbox`
   (bakes `pypdf` + `reportlab` so the container can run `--network none`).
2. In that agent's `shell_policy.yaml` set `mode: sandbox` plus
   `sandbox_launcher: "docker run --rm --network none -v {workdir}:/work -w /work {image}"`,
   `sandbox_image: ziro-pdf:latest`, `confine: true`. The project root mounts
   at `/work`, so relative paths like `tmp/doc.txt` resolve inside the container and
   files written there land back on the host.
3. Run it like any agent:
   `python -m ziro_cli.cli.chat_once --user u --agent <id> --message "summarize tmp/<file>.pdf into a summary PDF"`.

Verified: identical map-reduce summary output to the host agent, executed in a
Debian container (proven via `cat /etc/os-release` / `hostname`).
