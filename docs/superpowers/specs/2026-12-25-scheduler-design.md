# Scheduler (F55): wakeups and cron schedules

Status: draft for approval (2026-12-25).
Issue: [#198](https://github.com/hRupanjan/ziro/issues/198) (F55, wave 15).
Builds on: [2026-11-15-session-queue-steer-design.md](2026-11-15-session-queue-steer-design.md)
(F58, shipped), F13 `WorkerPool` and F45 root leases (shipped).
Interacts with: F57 (shipped in #289, #291, #292 and #293), F53 phase 1
(shipped in #284) and F60, whose Task 2 lands before this plan's Task 3.
Plan: [2026-12-25-f55-scheduler.md](../plans/2026-12-25-f55-scheduler.md).

Paths below are relative to `packages/ziro-core/src/ziro/` (`ziro/`) and
`packages/ziro-cli/src/ziro_cli/` (`ziro_cli/`).

## 1. Goal

The user or the agent schedules a prompt: once, at a time or after a delay, or
repeatedly on a cron expression. It fires while the thread is open, and, when the
user has installed the background runner, while ziro is closed.

### Requirements

1. One record per schedule, one claim rule, two ways to fire it.
2. A due schedule never interrupts a running turn, and never passes a line the
   user typed.
3. A schedule never starts twice for one due time, with any number of ziro
   processes alive on the machine.
4. A run that could not start (no key, busy thread, missing folder) stays due and
   says why. A run that started is never started again from the beginning.
5. A model cannot create a schedule without the user agreeing, in `auto` mode and
   after any earlier approval too.
6. An unattended run has no more rights than a queue job has today, and by default
   fewer: no unsandboxed shell (4.7).
7. Nothing installs itself into the OS without a command that says so.
8. Local times mean what the user meant across DST changes.

### Non-goals

- Several machines sharing one schedule list, in Postgres mode too (section 3).
- Schedules for SDK agents (`create_agent`). A host has its own scheduler.
- A graphical panel. `/schedule` lists and edits; a panel can come later.
- Sub-minute recurring schedules, seconds in cron, `@daily` style macros.
- Notifications (desktop, mail) when a run finishes.
- Chaining schedules or making one depend on another.

### Anti-goals: failures even if it technically works

- A recurring prompt the user forgot spends money for weeks unseen.
- The tool says "scheduled" when nothing will ever fire it.
- A run in the background and the open TUI write the same thread at once.
- A secret ends up in a unit file, a command line or a log.
- A web page or a repository gets a schedule created.

## 2. What exists today

Checked in the code at `45dd7e01`.

| Fact | Where | Meaning here |
|---|---|---|
| `SessionQueue` has kinds `steer`, `message`, `reinvoke`, `wake`, popped in that order | `ziro/queue/session.py:41-44` | a scheduled fire is a `wake`; requirement 2 is already met by the pop order |
| The TUI runs every `wake` through `_run_wake_turn`, which drops it unless the plugin `monitor_wake` opt-in is on and monitor output is unread | `ziro_cli/tui/app.py:2470` (`_run_queue_item`), `:1185` (`_wake_may_fire`) | **a scheduled wake put on the queue today would be silently dropped**; it needs its own branch |
| A thread switch clears all wakes | `_drop_monitor_ui_state` (`app.py:981`), `_clear_switched_queue` (`main.py:259`) | a claimed schedule must be released there, not lost |
| The REPL turns any queue payload into `str(payload)` | `ziro_cli/main.py:840-841` | the REPL cannot run a prepared `HumanMessage` yet |
| `WorkerPool._run_one` runs a headless graph: `ask` is denied, plugin shell hooks and stdio plugin servers stay off, no spawn tools | `ziro/queue/worker.py:199` | the out-of-session path; its gate is reused as it is |
| A job uses `JobMarker`, whose methods do nothing | `ziro/runtime/turns.py:115` | **a job does not hold the thread's lease**, so it can run beside a TUI turn on the same thread |
| `JobRegistry.recover` requeues every `QUEUED` and `RUNNING` job of the user, with no check that the owner is dead | `worker.py:93` | **a second process steals and re-runs a live job**; rare today, routine with a background runner |
| A job's agent files, trust and `.env` come from the process's working directory | `chat_once.submit` passes `workspace` only into `configurable` | one process cannot serve several projects |
| `record_turn` skips thread ids containing `::` | `ziro/state/threads_index.py:198` | a default job thread never shows in the pickers |
| `BaseStore` offers put, get and search; no compare-and-set | `worker.py:8-14` | a lease per record cannot be built on the store alone |
| `resolve_mode` reads the thread's stored mode | `ziro/permissions/mode.py:151` | a job on a thread left in `auto` would run in `auto` |
| `auto` lifts every `ask` | `mode.py:136-139` | requirement 5 needs a rule of its own |
| A durable, thread or session grant returns `allow` before any `ask` rule | `ziro/permissions/policy.py`, step 4 | one earlier approval would let later calls through; the rule must come first |
| A plain `allow` is saved as a thread grant when the decision's scope is `thread`, the policy default | `ziro/graph/nodes.py:1533`, `:1673`; `permissions/models.py:45` | the same hole without anyone choosing "always" |
| `submit` creates the job id itself; `_run_one` knows its own turn only by the newest human message | `worker.py:125`, `:36-42`, `:309-329` | a recovered job on a thread the user has since used **sends its prompt again**, or continues the user's own turn |
| `chat_once.submit` refuses when `queue.enabled` is false, the default; `WorkerPool` does not look at the flag | `ziro_cli/cli/chat_once.py:127` | `fire` uses the pool directly |
| `JobRegistry.list` searches with the store's default limit of 10 | `worker.py:90-91` | recovery can miss jobs; fixed in the correctness follow-ups plan, task 7 |

### Corrections to the issue

- The issue maps `ScheduleWakeup` to "nothing". It is stronger: the name is in
  `ALWAYS_DROPPED` (`ziro/plugins/tool_map.py:37-39`) and must leave that set.
- The issue names `_pending_wakes` and `_pending_reinvokes`. F58 replaced both
  with `SessionQueue`.
- The issue puts the in-session task in `TurnRunner.session()`. The queue belongs
  to the front-end, so the front-end polls.
- The issue says every run is tagged in Langfuse. Queue jobs attach no Langfuse
  handler at all today (`_job_config`). This design adds it for scheduled jobs.
- The issue asks for a TUI panel row per schedule. `/schedule` lists them instead;
  a panel can come later (non-goals).
- The issue asks for install and uninstall to pass on Windows CI. The entry content
  is tested everywhere; the live install stays a manual check per OS (section 6).

## 3. Approaches

### Where records live

| | Approach | Trade-off |
|---|---|---|
| **A (recommended)** | One JSON file, `<user data dir>/schedules.json`, changed only under `state.fileio.file_lock` | Real read-check-write, readable by a small process that never opens the store or the embedder. The threads index already works this way in both modes. One machine only. |
| B | The LangGraph store, as the issue proposes | No compare-and-set, so the "fires once" rule rests on luck. Opening it loads the store stack every time. |
| C | A SQL table beside `spawn_record` | Correct on Postgres and several machines. But `spawn_record` is per workspace and schedules are per user, so it is a new database, two dialects and migrations, for a case nobody has. |

A keeps the store API small (4.2), so C can replace the file later.

### How out-of-session runs happen

| | Approach | Trade-off |
|---|---|---|
| **A (recommended)** | A small loop, `ziro schedule run`, that starts one child process per due schedule in that schedule's folder; the child runs one `WorkerPool` job | Each run gets its own project config, trust and `.env`. The loop stays light, a crash or a leak dies with the child, and after an upgrade the next child is the new version. |
| B | A loop holding one `WorkerPool` | Cheaper per run, wrong for more than one project: config loaders read the process's folder and the environment is frozen at import. |
| C | No loop: the OS timer runs a one-shot check every minute | Nothing to keep alive. But systemd kills a unit's children when the one-shot exits, and waiting for them blocks the next check. |

## 4. Design

### 4.1 The record

`Schedule` in `ziro/scheduler/models.py`:

- `id` (`sch_` and 8 hex), `user_id`, `agent_id`, `flavour`, `workspace`
  (absolute path), `thread_id`, `new_thread`;
- `kind` (`once` or `cron`), `cron`, `tz` (an IANA name), `prompt`,
  `created_by` (`agent` or `user`), `created_at`, `enabled`;
- `next_run` (UTC, or none when finished), `due_at` (the due time of the run in
  progress), `last_run`, `last_status` (`done`, `error`, `blocked`, `timeout`),
  `last_error`, `last_thread`, `job_id`, `resumes`, `resume_after`, `limit_s` (the time limit of the run in
  progress);
- `claim`: `{owner, token, at, begun}` or none. `owner` is F45's `OwnerId`
  (`ziro/subagents/leases.py`).

`thread_id` is the root thread. Only the main agent can create schedules: a
subagent's thread is deleted after its run, so the tools refuse when
`subagent_depth` is above 0.

A finished `once` record is kept 7 days so `/schedule` can show its result, then
removed at the next write.

### 4.2 Claiming

Every change happens inside the file lock.

1. **Claim.** Takes records that are enabled, due, and unclaimed. A claim whose
   owner is provably dead (`owner_is_dead`) counts as none, and so does one that
   has not begun, is older than an hour and was not refreshed.
2. **Begin.** Called at the moment the turn or job starts. Checks the token, puts
   the due time in `due_at`, moves `next_run` to the next occurrence, and makes
   the calling process the owner.
3. **Finish.** Writes the result and clears the claim.
4. **Release.** The run did not happen: `next_run` goes back to `due_at` (or a
   retry time) and the reason is kept. Allowed before begin, or after it when the
   turn was refused before the model was called.

So a crash before begin runs again; a crash after begin does not start over
(4.5). On Windows `file_lock` can give up after about 10 seconds and go on
unlocked (#244). After writing, a claim re-reads the file and counts only if its
own token is there.

### 4.3 Times

- Cron has 5 fields: numbers, `*`, lists, ranges, steps, English month and day
  names, 0 and 7 for Sunday. When day-of-month and day-of-week are both
  restricted, either one matching is enough (standard cron).
- An expression with no match in the next 8 years (`0 0 31 2 *`) is refused.
- `next_run` is always computed from local wall time in the record's zone, never
  by adding 24 hours.
- **Clock goes forward:** a time inside the gap fires at the first minute after it.
- **Clock goes back:** a time that occurs twice fires at the first one. An
  expression whose hour field covers all 24 hours fires in both, so
  "every 30 minutes" never pauses for an hour.
- `at` without an offset is local time. When the host's zone has no IANA name
  (`tz_name` in `ziro/context/env.py` falls back to an abbreviation, as on
  Windows), cron creation asks for an explicit `timezone`.

### 4.4 Fire in session

The TUI and the REPL check every 5 seconds for due records of the **open thread**
in the current workspace, if they belong to the current agent and flavour. A poll survives suspend and clock changes; a sleep until
the next due time does not.

A due record becomes one `wake` item. Its message is a notice line and the prompt:

```
[Scheduled run sch_3fa9c1d2, set by you on 2026-12-24 18:02, due 2026-12-25 09:00 Europe/Berlin]
Check whether the nightly build passed and summarise the failures.
```

- It is built with `make_human(parse_refs=False)`, so an `@path` in a prompt never
  attaches a file.
- Its tag is `ziro_schedule`. It is **not** in `_SYNTHETIC_HUMAN_TAGS`: it starts
  a turn, and compaction and transcripts keep it. No existing scan changes.
- `new_thread` records never fire in session: they would take over the screen.
  They belong to the runner.
- An `ask` in this turn opens the normal prompt, and waits if the user is away.

### 4.5 Fire out of session

`ziro schedule run`:

1. takes the single-runner claim (a second runner exits 0 with one line);
2. every 15 seconds claims due records. A record aimed at a thread waits 15
   seconds past due, so an open session gets it first;
3. starts `ziro schedule fire <id> --token <t>` in the record's folder, at most 2
   at once, and kills the process tree after `max_run_s`.

`ziro schedule fire` runs one job through `WorkerPool`:

- begin, submit, drain, finish, then `record_turn` so the thread shows in the
  picker with the reply in it. A `new_thread` record gets a fresh indexed id.
- `fire` creates the job id and gives the same id to begin and to submit, so a
  crash at any point after begin leaves a record that names its job.
- **It ignores `queue.enabled`** and `requeue_running_on_start`. Those govern jobs
  the user submits. The approved schedule is the opt-in here, and only
  `researcher` turns the queue on.
- **The job holds the thread's lease.** For a thread without `::` the worker uses
  `IndexMarker`. If another process is mid-turn the job is `REJECTED` with the
  existing busy message, and the schedule is released to retry in 5 minutes.
- **A thread with a cut-off turn is not written to.** The schedule is `blocked`
  until the user has answered the resume offer.
- **Jobs have owners.** `QueuedJob.owner` is set at submit; `recover` skips a job
  whose owner is alive. An owner on another host name, as after a container was
  recreated, counts as dead when its 30 s heartbeat has expired. Old rows without an owner behave as today. This also fixes
  `chat_once --submit` stealing another process's job. A general recovery also
  skips scheduled jobs: only `fire --resume` may continue one, in its own folder.

**After a crash** the runner starts `fire --resume`, once per run: after a second
crash the run ends as `error`, or a run that kills its process would cost money for
ever. It never sends the prompt a second time:

| What it finds | What it does |
|---|---|
| No job row, or a job that never started | nothing ran: release, so the schedule is due again |
| The thread's newest user message is this job's, turn unfinished | continue it from the checkpoint |
| The same, turn finished (here, or by the user through the resume offer) | record the reply, run nothing |
| Anything else: the user has typed since, or the prompt never reached the thread | job and schedule end as `error: interrupted`, run nothing |
| The thread is busy | someone else has it now: the same as the row above |

The first look happens before the lease, so a cut-off turn of the user's own keeps
its marker and its resume offer. The state is read again once the lease is held,
because the user can type in between.

**After the time limit** the runner kills the process tree and records `timeout`,
which ends the claim, so the run is never picked up as a crash. A killed process
leaves its job `RUNNING` and the thread marked as cut off, so the runner then
starts `fire --settle` (at most 2 minutes). It marks the job `ERROR` first. Then,
only if the thread's newest user message is still this job's, it takes the lease,
closes the open tool round and clears the marker. If settling fails, the marker
stays and the next run is `blocked` with the usual resume offer: visible, and
nothing runs twice. The child writes its agent's `max_run_s` into the record at
begin; before that the default applies.

### 4.6 Secrets when nobody is there

The runner itself needs no key. The child resolves the provider key like any
launch: process environment first, then the configured sources.

| Key source | Unattended |
|---|---|
| `<home>/.env` | works |
| OS keyring (default) | works while the user's login session has the keyring unlocked. After a boot with no login it is locked or absent. |
| Passphrase | there is no terminal, so `_passphrase_key` raises; works only with `ZIRO_SECRETS_PASSPHRASE` in the runner's environment |
| `ZIRO_SECRETS_KEY`, KMS entry point | works; the user supplies the variable or the cloud identity |
| Other sources in `ZIRO_SECRET_STORES` | works; the unit carries the variable |

- A key that cannot be read makes the run `blocked`, never `error`: nothing ran,
  the record stays due, and it retries every 5 minutes. The next time the user
  opens the thread it fires there. The reason names the variable, never a value.
- A keyring that opens an unlock dialog and waits is bounded by the child's
  timeout, and also ends as `blocked`, because begin comes after the key check.
- **F57's `install()` moves `ZIRO_SECRETS_KEY` and `ZIRO_SECRETS_PASSPHRASE` out
  of `os.environ`.** A runner that called it would start children without them. So
  `ziro schedule run` is dispatched in `main()` before `install()`; `fire` goes
  through it normally.
- `ziro schedule install` never writes a secret into a unit file. It prints which
  key source is active and what that means unattended. For a passphrase it names
  the systemd drop-in with an `EnvironmentFile` that the user creates, mode 600.
- One runner serves one home: the unit carries `ZIRO_HOME`, and its name has a
  short hash of the path when the home is not the default. It also carries
  `ZIRO_SECRETS_KEY_SOURCE` and `ZIRO_SECRET_STORES` when set: they are names, not
  secrets, and are read only from the real process environment.

### 4.7 Rights of an unattended run

As a queue job today: `ask` becomes a refusal, and dangerous plugin parts stay
off. Three additions:

1. **Shell.** `schedule.unattended_shell` is `sandbox` (default) or `policy`. With
   `sandbox`, a job whose shell is not in `mode: sandbox` gets
   `turn_exclude_tools: ["shell:*"]`. This matters for `coder`, which may run host
   commands without asking. In `mode: sandbox` the F53 rules hold unchanged: when
   `srt` is missing the command is refused with "sandbox unavailable", never run
   on the host. The unit records the `PATH` seen at install time, because systemd's
   default would not find `srt`, `node` or `rg`.
2. **Mode.** A thread left in a mode with preset `auto` or `accept_edits` runs in
   the agent's start mode instead, or in `normal` if that is one of the two as well.
   Stricter modes are kept.
3. **What the sandbox does not cover.** User-configured MCP servers and file writes
   the policy allows still run on the host (F53 phase 1 covers the shell only). The
   docs and the `install` output say so.

### 4.8 Creating schedules

Tools in the deferred namespace `schedule`:

- `schedule_wakeup(prompt, delay_s=None, at=None)`: exactly one of the two;
  `delay_s` from 60 to 30 days;
- `create_schedule(cron, prompt, timezone=None, new_thread=False)`;
- `list_schedules()`: this user's records in this workspace;
- `delete_schedule(id)`.

**Approval.** `schedule_wakeup` and `create_schedule` ask every time, unless a
policy `allow` rule matches them.

- The rule is in `evaluate`, not only in shipped YAML, so an agent with
  `default_action: allow` asks too, and no mode lifts it: not `auto`, and not a
  mode's own `allow` list, because an untrusted project may define modes.
- It comes after `deny` and **before remembered grants**, so a grant that already
  exists changes nothing.
- The prompt offers only `allow` and `deny`. An approval covers that one call and is
  never saved, not even as the thread grant a plain `allow` normally leaves. A
  plugin hook cannot answer it. Destructive git commands already work this way.
- Turning permissions off (`enabled: false`) still allows everything, as everywhere.

The prompt shows the text, the time in words and the next three runs. With nobody to
ask, creation is refused; that covers scheduled runs, so a schedule cannot breed
schedules.

**Honest result.** When no runner is installed the tool result and the prompt say:
"No background runner is installed. This fires only while this thread is open."
Creating a `new_thread` schedule without a runner is refused with the install
command.

**Limits** (`schedule` section, `schedule_policy.yaml`): `enabled` (true),
`max_active` (20 per user), `min_interval_s` (300, checked against the next 50
occurrences), `catch_up` (`one` or `none`), `unattended_shell`, `max_run_s`
(1800). An untrusted project's `schedule` section is ignored whole.

**Plugins.** Claude Code's `ScheduleWakeup` maps to `schedule:schedule_wakeup`
(`delaySeconds` to `delay_s`, `prompt` to `prompt`).

### 4.9 User surfaces

- `/schedule` lists: id, next run, prompt start, last result, and whether a runner
  is alive. `/schedule in 10m <prompt>`, `/schedule at "2026-12-26 09:00" <prompt>`,
  `/schedule cron "0 9 * * MON-FRI" <prompt>`, `/schedule pause|resume|delete <id>`.
  Same code in TUI and REPL.
- `ziro schedule list|delete|run|install|uninstall|status`.
- `install` writes one user-level entry, prints its path and content, and starts
  it. `uninstall` removes exactly that.

| OS | Entry |
|---|---|
| Linux | systemd user **service** with `Restart=on-failure`. Logged-out runs need `loginctl enable-linger`, which is printed, not run. |
| macOS | launchd agent with `KeepAlive` |
| Windows | Task Scheduler entry every 5 minutes; while a runner lives the task does not start another. Settings travel as arguments, the time limit is off, and it runs on battery |

- The entry starts the PATH shim (`core/install_layout.shim_path`), so an upgrade
  needs no change to it. A source checkout without a shim uses `sys.executable -m`.
- Deleting a thread disables its schedules and says how many.

### 4.10 Missed runs

A due time that passed while nothing ran is still in `next_run`, so it fires once
at the next check, however many windows were missed. The notice line shows the
original due time. With `catch_up: none`, a cron record more than 5 minutes late
moves to its next occurrence with no run; a `once` record always fires.

## 5. Error handling

| Case | Behaviour |
|---|---|
| Folder gone | `blocked: folder not found`, retried every 5 minutes |
| Thread deleted | record disabled, reason kept |
| Agent disabled or removed | `blocked`; never runs on a different agent |
| Step limit or model error | `error`; a cron record goes on at its next time |
| Over `max_run_s` | process tree killed, `timeout`, then job and thread are cleaned up (4.5) |
| `schedules.json` unreadable | nothing fires, the file is kept as `.corrupt`, `/schedule` says so |
| TUI closed with a claimed wake | the owner is dead, the claim is free |

Nothing in the scheduler prints from the graph thread. The runner's log goes to
`<home>/logs/schedule.log`.

## 6. Testing

- Cron and DST: pure tests over `Europe/Berlin`, `America/New_York`,
  `Australia/Lord_Howe` (a 30 minute shift) and UTC, month ends, 29 February.
- The store: two real processes claiming the same record 200 times never both win.
- Session: claim to `wake` to turn; the typed-line order; thread switch; quit.
- Worker: owner check, lease, busy thread, cut-off thread, mode and shell rules.
- Approval: each kind of existing grant, and that an approval saves none.
- Runner: hermetic e2e with the scripted model and a 60 second wakeup shortened by
  test constants; kill between begin and finish, with and without a user turn
  after it; a run over its limit followed by the next cron run.
- OS entries: content tests everywhere. A live install and uninstall is a manual
  check per OS until #175 gives CI a Windows job.

## 7. Decisions for the owner

| # | Question | Recommended default |
|---|---|---|
| 1 | Records in a locked JSON file (one machine) rather than the store? | Yes |
| 2 | May an unattended run use an unsandboxed shell? | No. `unattended_shell: sandbox`; the user can set `policy` |
| 3 | Does creating a schedule ask even in `auto` mode? | Yes |
| 4 | Where does a cron run go: the same thread, or a new one each time? | The same thread, so the user finds it on next open; `new_thread` is a choice. The cost is a growing thread that compaction trims |
| 5 | Is the feature on by default? | Yes, since nothing fires without an approval |
| 6 | Does F55 wait for anything? | F57 has shipped, so F55 carries the dispatch order rule (4.6). Task 3 waits for F60 Task 2 |

## 8. Dependencies

- Needs shipped work: F58 (queue), F13 (worker pool), F45 (leases).
- Needs the paging fix of `JobRegistry.list` from
  [the correctness follow-ups](../plans/2026-12-25-correctness-followups.md), task 7.
  If F55 lands first, its plan's task 6 carries that fix.
- F57 (shipped): `schedule run` is dispatched before its `install()`. See 4.6.
- F60 Task 2 moves the permission gate that plan Task 3 edits.
- F51 reuses the `one_shot` field this feature adds.
- F53 follow-ups: when MCP servers, hooks and file tools move into the sandbox,
  point 3 of 4.7 shrinks. Nothing here blocks on it.

## 9. Left to the builder

- Wording of the `/schedule` table and of the status lines.
- Whether the Windows entry can avoid a visible console window (plan, task 8).
