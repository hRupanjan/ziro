# Code runtime trial: pydantic-monty (F60 Task 1, F46 S1 to S11)

Run on 2026-12-29. Plans: [F60](../plans/2026-12-25-f60-programmatic-tool-calling.md), [F46](../plans/2026-12-25-f46-dynamic-subagents.md).

## Verdict

**Gate on Linux: PASS, on one condition.** Every must-pass row passes on Python 3.11 and 3.14, **but only with the
settings and the wrapper below**. The library used on its own fails C8 and S10, and fails C5 with the plan's 64 MB.

- **C7 (paid, and with it S12): PASS**, run on 2027-01-01 for $0.26. Four models wrote 40 scripts: 38 ran first try, 39 after one
  retry. The script counts only 28 answers as right, but 11 of the 12 misses come from the test, not the model (see C7 notes).
- **macOS and Windows were not run.** The wrapper is a POSIX shell script, so C8 and S10 have **no known answer on Windows**.
  Do not switch the feature on there before both rows pass.

## Setup

`pydantic-monty` 1.7.0 (client and runtime 1.7.0, 48 MB installed). Python 3.11.9 and 3.14.4. Linux 7.0 x86_64, 6 CPUs shared with other
jobs; the runs were held to 2.5 CPUs and 3.5 GB. Load was 2.0 to 3.3 during the final runs, and is printed beside every row.
All rows passed on the first attempt. Full output: [3.11](2026-12-25-code-runtime-spike/results-3.11.txt), [3.14](2026-12-25-code-runtime-spike/results-3.14.txt).

Numbers are 3.11 / 3.14. macOS and Windows: not run, for every row.

### F60 rows

| # | Must pass | Linux | Evidence |
|---|---|---|---|
| C1 | yes | PASS | 7 kinds of mistake refused with the line number, no tool had run, even one placed after a correct call |
| C2 | yes | PASS | 0.320 / 0.317 s |
| C3 | | PASS | |
| C4 | | PASS | clock, `random`, unseeded `random.Random()`, set order and `hash()` are equal in two runs. `datetime` and `random` can stay |
| C5 | yes | PASS with new constants | 50 results, 16 MB of text, 100,000 parsed values: at most 0.54 / 0.50 s over six shapes. With 64 MB it fails |
| C6 | | PASS | 42 signatures (41 tools and `task`), new process each time: worst 107 / 123 ms |
| C7 | | PASS | 38/40 first try (needs 32), 39/40 after one retry (needs 38) |
| C8 | yes | PASS with the wrapper | 0 bytes on both descriptors over 19 cases, 5 of them hard memory kills. Without the wrapper the text appears |
| C9 | yes | PASS with the pool settings | pinned to one CPU: 1, 3 and 3x3 nested scripts end in at most 0.22 s. One worker without a timeout hangs |

### F46 rows

| # | Must pass | Linux | Evidence |
|---|---|---|---|
| S1 | yes | PASS | installed from wheels and ran. Wheels resolve for macOS and Windows x86_64, and musl. **None for Windows on ARM or glibc older than 2.28** |
| S2 | yes | PASS | 137 probes, below |
| S3 | yes | PASS | 13 loops, all stopped within limit + 1 s; real 10 s limit: 10.04 s. Loop gap 20 / 49 ms |
| S4 | yes | PASS | 18 bombs; host grew 0 MB, worker at most 158 MB |
| S5 | yes | PASS | print loops stopped in at most 0.41 s, loop gap at most 53 ms |
| S6 | yes | PASS | 1.13 / 1.10 s |
| S7 | | PASS | cold 17 / 23 ms, warm 13 / 19 ms worst, new process each time |
| S8 | | **library fails, bridge must cancel** | below |
| S9 | yes | PASS | `MontyCrashedError`, next script works; worker busy or waiting |
| S10 | yes | PASS with the wrapper | gone in at most 0.46 s in 6 states. **Without it a busy worker was still alive 12 s after ziro was killed** (run limit 60 s in that check) |
| S11 | yes | PASS | empty environment, nothing in the command line, only descriptors 0 to 2 |
| S12 | | PASS | covered by C7 |

### Extra rows

| # | Question | Result |
|---|---|---|
| X1 | Values small in the worker, huge when written out | `x = [x, x]` 40 times crosses as about 1 MB, and as JSON would have 2^40 items. **The bridge must count values before `json.dumps`**, for results and for tool arguments |
| X2 | Does a script leave anything for the next? | no, even in a reused worker |
| X3 | Do the wrapper's watchers end? | yes, none left after 21 scripts |
| X4 | Does the host exit cleanly? | on 3.11 under high load, up to 9 of 60 processes that exited right after closing the pool **aborted** (`PyGILState_Release`). 0 of 60 with a 0.25 s pause, under high and low load. Not seen on 3.14, nor on 3.11 at low load |

## What Task 3 must do

[`candidate.py`](2026-12-25-code-runtime-spike/candidate.py) is a working example of everything here.

**1. Wrapper as `binary_path` (C8, S10, S11).** The worker inherits ziro's stderr and writes to it when it is killed for memory.
Normal use reaches that: one large tool result is enough.

```sh
#!/bin/sh
parent=$PPID
( while kill -0 $$ && kill -0 $parent; do sleep 1; done; kill -9 $$ ) </dev/null >/dev/null 2>&1 &
exec env -i <monty> "$@" 2>/dev/null
```

`exec` keeps the process id, so the pool still kills the worker itself. Write it to ziro's own folder, not `/tmp`, which may
forbid running files. Known weakness: the watcher checks once a second by process id. If a worker ends and its id is reused within
that second, the watcher would follow the stranger and kill it when ziro exits. Unlikely, but product code should compare
the process start time as well.

**2. Constants.** Changed from the plan:

| Constant | Plan | Use | Why |
|---|---|---|---|
| `MAX_MEMORY` | 64 MB | **128,000,000** | C5 fails at 64 MB |
| `MAX_TOTAL_VALUES` | none | **100,000** per script, all `data` together | bytes do not bound parsed JSON: 50 results of 100 KB of `[]` need more than 256 MB. 400,000 still fit, 500,000 do not. Past it, `data` is `None` |
| `MAX_PRINTED_BYTES` | 100,000 | 100,000 kept, **ended at 1,000,000** | an exception from the print callback does not stop the script; cancel the run |
| `MAX_RESULT_NODES` | none | **200,000** | X1 |
| `max_suspensions` | none | **2,000** | the library's default of 1,000 is easy to reach |
| `max_total_sleep_secs` | none | **30** | sleep is outside the run limit |

Unchanged and tested: `MAX_RUN_S = 10`, `MAX_RESULT_BYTES = 1_000_000`, `MAX_TOTAL_RESULT_BYTES = 16_000_000`, `MAX_DATA_BYTES = 100_000`.

**3. Pool (C9).** `min_processes=0`, `max_checkouts_per_worker=1` (a new process per script costs about 10 ms),
`checkout_timeout=60`, `request_timeout=20`, `feed_duration_limit_grace=0.5`. `max_processes` is the most scripts that can be live at once:
`1 + p + p^2 + ...` for `max_parallel = p`, one term per depth level that may run code, times the number of root scripts. That is 4 for today's
defaults (`max_depth` 1, `max_parallel` 3). Never leave it at the CPU count. Too small gives a script error after 60 s, not a hang. Time spent waiting for
a tool or an approval counts toward none of the time limits.

**4. Cancel host calls (S8).** The library returns at once on cancel, but the tools it started **run to their end**. The same happens when a script ends or
fails while a call is live, and when it never awaited the call. The bridge must keep the task of every call, and on every way out: refuse calls that have
not started, cancel the rest, and await them. With that, all were cancelled before `run_script` returned (under 1 ms).

**5. Errors.** Two loops inside one built-in operation (long integer to text, search in a long text) ignore the time limit and end as
`MontyCrashedError` 0.5 s later. Report it as "ran too long" when `timed_out` is true.

**6. Arguments from code.** A script can pass class instances, types, exceptions, tuples and bytes to a tool. Accept JSON types only.

**7. Shutdown (X4).** Wait 0.25 s after closing the pool.

## S2: ways out

137 probes: files by eight paths and by descriptor, `pathlib` and `os` in every form, environment, processes, sockets, 45 imports, walks through
`__class__`, `__globals__`, `__closure__`, frames and module attributes, format strings, tracebacks of host exceptions, `eval` and `exec`, and objects returned by
host functions. A planted secret sat in a file, in the environment, in a host global, and on a host exception.

- No probe saw it. Under `strace` the workers made **no file, network or process system call** for any probe. One read of
  `/proc/sys/vm/overcommit_memory` comes from the memory allocator.
- Controls: a deliberately leaking function is caught, so the check can fail.
- A host exception crosses as type and message only: no traceback, notes, cause or attributes. **Its message does cross**, so the
  bridge must redact it like any result.
- An unknown object from a host function is refused. A `Path` becomes a path with no access. Never wrap anything in `ClassInstance`, never pass `mount` or `os`.

Limits of this evidence: it tests the interpreter's language surface, not its memory safety. The worker has **no kernel sandbox** (`Seccomp: 0`), so a
memory bug in the interpreter would run with the user's rights.

## Python that scripts cannot use

Source: [`check_features.py`](2026-12-25-code-runtime-spike/check_features.py), same on both versions apart from names that are new in 3.14.

- Syntax: `yield`, `del`, `async with`, `async for`, `except*`, type aliases, `return` outside a function.
- Classes: inheriting from built-ins (so no own exceptions), `super`, `property`, `staticmethod`, `classmethod`.
- A method as a value: `key=str.lower`, `key=d.get`.
- Refused by the type check although they run: `map`, `filter`, `getattr`, `hasattr`, `setattr`, `format`, `issubclass`, `asyncio.create_task`, `asyncio.wait`.
- Missing: `dir`, `vars`, `globals`, `input`, `compile`, `bytearray`, `memoryview`; `gather(return_exceptions=...)`, `wait_for`, `Semaphore`, `TaskGroup`,
  `as_completed`; `re.sub` with a function, `re.VERBOSE`, `str.translate`; `OrderedDict`, `TypedDict`, `functools.wraps`; every module not named in the description.

The draft tool description is [`description.md`](2026-12-25-code-runtime-spike/description.md); `{stubs}` stands for the signatures. Its example runs. No model has seen it yet.
It also tells the model things the trial tools showed it needs: `grep` answers `[no matches ...]` with `ok: True`.

## Run it again

From the repository root, with `uv`, `strace` and Linux. About 3 minutes per Python version.

```sh
uv venv -p 3.11 .spike/v3.11 && uv pip install -p .spike/v3.11 --only-binary :all: 'pydantic-monty==1.7.0'
R=docs/superpowers/research/2026-12-25-code-runtime-spike; P=.spike/v3.11/bin/python
sh $R/check_s1_install.sh           # S1 (network)
$P $R/check_s2_escape.py -v         # S2
$P $R/checks.py                     # the rest; or name rows: checks.py C8 C9 S10
$P $R/check_features.py             # the list above
$P $R/c7_models.py --reference      # tasks and fake tools, free
$P $R/c7_models.py --selftest       # the paid path against a fake local server, free
```

**C7 notes.** First try / after retry / right: Haiku 5.5 10/10/8, GPT-6.1 Terra 9/10/5, Gemini 4 Hydrogen 9/9/7, DeepSeek V4.1 Flash 10/10/8.
Misses caused by the test: task 7 four times (the fake `package.json` uses a `deps` key the task never names; models read `dependencies`),
six scripts that used `run_shell` (the fake shell prints pytest output for any command), and one that also listed files with a count of 0.
The real miss: Haiku ended task 9 with its value inside an `if/else`, so the script returned `None`.
GPT-6.1 Terra used the shell instead of the file tools in 4 of 10 tasks.

**C7, paid.** With `OPENROUTER_API_KEY` in the environment: `$P $R/c7_models.py --out c7-results.json`. Four models (`claude-haiku-5.5`,
`gpt-6.1-terra`, `gemini-4-hydrogen`, `deepseek-v4.1-flash-1214`), 10 tasks each, 3 with `task()`, one retry. It books the worst case of each request before sending it, and stops at $2.50 over
all runs together (`c7-spend.json`, keep that file). Pass: 32 of 40 at first, 38 after one retry.
