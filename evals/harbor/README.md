# Harness evals with Harbor

Runs ziro as a [Harbor](https://github.com/harbor-framework/harbor) installed agent, so
SWE-bench Verified and Terminal-Bench grade the harness with the model held fixed.
Background and sources: [`docs/harness-evals-research.md`](../../docs/harness-evals-research.md).

## What one trial does

1. Builds wheels of **this checkout** (once per Harbor process) and installs them in the
   task container with `uv tool install` on a uv-managed Python, apart from the task's
   own interpreter.
2. Runs one headless turn in the task's working directory:
   `ziro --user eval --flavour development --mode auto -p "<task>" --json`.
   The `development` flavour opens on `coder` with web search and fetch off.
3. Pins ONE model for the parent and every subagent: `ZIRO_LLM_PROVIDER`, `<P>_MODEL`
   and all three tier vars (`<P>_PLANNING_MODEL`, `<P>_EXECUTION_MODEL`,
   `<P>_FAST_EXECUTION_MODEL`). Every bundled subagent's `model:` is a tier token, so
   nothing can resolve to another model.
4. Uses a fresh `ZIRO_HOME` under `/logs/agent/ziro-home`, which Harbor syncs back with
   the trial, so checkpoints of the parent and each child thread are on the host.
5. Records ziro's exit code (3 = step limit) instead of failing, so the verifier still
   grades what the agent left behind.

## Run

Harbor needs Python 3.12 or 3.13 (a dependency does not build on 3.15) and Docker.

```bash
uv venv ~/.venvs/harbor -p 3.13 && uv pip install -p ~/.venvs/harbor harbor
H=~/.venvs/harbor/bin/harbor

# export the tasks once and cut the agent phase off from everything but the model API
$H download swebench-verified -o jobs/datasets
uv run --env-file .env python -m evals.harbor.restrict_network jobs/datasets/swebench-verified --provider anthropic
D=jobs/datasets/swebench-verified

# install check only: no model calls, no key needed
PYTHONPATH=. $H run -p $D -i django__django-11099 \
  -a evals.harbor.ziro_agent:ZiroAgent -m anthropic/<model> \
  --install-only --skip-credential-checks -n 1 -y

# subagents on vs off, same model, same tasks, 3 trials each
for arm in true false; do
  PYTHONPATH=. $H run -p $D -i '<glob>' \
    -a evals.harbor.ziro_agent:ZiroAgent -m anthropic/<model> \
    --ak subagents=$arm --ak time_budget=2700 -k 3 -n 1 --env-file .env \
    -o jobs --job-name subagents-$arm -y
done
uv run python evals/harbor/report.py jobs/subagents-true jobs/subagents-false
```

**Always run from the restricted export, never `-d swebench-verified`.** SWE-bench tasks
leave the network public, and with it the agent downloads the upstream fix instead of
writing it: in the first 30-trial run, 28 trials fetched newer Django releases or the
fix commit from GitHub, and the only 2 that did not were the 2 failures.
`restrict_network` sets the agent phase to an allowlist holding only the provider's API
host; image setup, the ziro install and the verifier keep their network. Pass the same
`--provider` as `-m`.

Time budget: `--ak time_budget=<seconds>` sets `ZIRO_TIME_BUDGET`, so every model call
ends with the time left and, in the last 20%, a note to finish. Set it a few minutes under the
task's agent timeout (2700 for SWE-bench's 50 minutes). In the 30-trial hard5 run, 7 trials
had a passing fix and kept checking it until the kill.

Local models: ziro's embedding model and search reranker (about 175 MB) are copied into the
container from the host's Hugging Face cache, because the agent phase cannot reach
huggingface.co. Without them memory search failed in every trial. Run ziro once on the host
so both are cached; the adapter refuses to start otherwise.

Offline note: when the probe proves the network closed, the adapter appends
`ziro_run.OFFLINE_NOTE` to the task, saying there is no internet access and the fix must
come from the repository. Without it, DeepSeek V4.1 Flash spent about 30 of 50 minutes of
one trial probing mirrors, proxies and local caches for the upstream fix. That is model
behaviour, not harness behaviour, and it buries the difference between arms. Runs before
this note are not comparable with runs after it.

Host routing: OpenRouter serves one model from many hosts, and they behave differently
(in a 48-call probe of DeepSeek V4.1 Flash, every runaway reasoning trace and the one
error came from Cohere). Set `OPENROUTER_PROVIDER` on the host, a JSON object such as
`{"ignore": ["Cohere"]}`, and the adapter passes it into the container. Record it with
the results: trials routed differently are not comparable.

Traces: when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are in the env file, the
adapter passes them (and `LANGFUSE_HOST`) into the container and `restrict_network` also
allows the Langfuse host, so each trial uploads its trace live. Run `restrict_network` with
the same env file as `harbor run`; re-running it on an export it restricted before updates
the allowlist in place.

The adapter enforces this. Before ziro starts, it probes PyPI and GitHub from inside the
container during the agent phase; if any of them answers, the trial fails with "network
is open during the agent phase" and ziro never runs. A probe that proves nothing (no
curl, unreadable output) counts as open.

Run from the repo root (`PYTHONPATH=.` makes `evals.harbor` importable). `-m` takes
`anthropic/`, `openai/` or `openrouter/` followed by the model id, and the matching
`<P>_API_KEY` must be in the environment or the `--env-file`.

Agent options (`--ak`): `subagents=false` writes a user-layer
`agents/coder/settings.yaml` with `subagents.enabled: false`; `code=mixed` or `code=only`
writes `code.mode` there and installs the `code` extra (`off` is the default); `python=3.12` picks the
interpreter ziro runs on; `open_network=true` skips the closed-network check, for a
benchmark whose tasks need the network (some Terminal-Bench tasks install packages),
never for SWE-bench. `workflow=true` (needs subagents on) appends a note telling the agent
to plan with the `planner` subagent when the task is unclear (it may skip that), implement,
have `reviewer` check the diff, and fix what it finds; compare it against a plain `subagents=true` arm.

### Tools called from code (F60)

```bash
for arm in off mixed only; do
  PYTHONPATH=. $H run -p $D -i '<glob>' \
    -a evals.harbor.ziro_agent:ZiroAgent -m anthropic/<model> \
    --ak code=$arm --ak time_budget=2700 -k 3 -n 1 --env-file .env \
    -o jobs --job-name code-$arm -y
done
uv run python evals/harbor/report.py jobs/code-off jobs/code-mixed jobs/code-only
```

**These arms have not been run yet.** Run them on at least three models. The bar for proposing a new default:
`mean_reward` does not drop and billed tokens fall by at least 15%. `scripted_trials` must not be 0 in the `mixed` and
`only` arms, or they measured nothing. Subagents have a `code` setting of their own, which stays `off`, so compare
with `--ak subagents=false` to see the coder alone.

## Report

`report.py` prints one row per trial (reward, exit code, agent seconds, spawn calls,
subagent runs and how each ended, parent, child and total tokens, and of the parent the
tokens read from the provider's cache, model turns and `run_code` scripts) and a summary per
job: mean reward, pass@k and pass^k over the trials of each task, step-limit hits,
errors, mean tokens, model turns, seconds and spawns, and how many trials delegated or ran a script at all.

Child threads are deleted when a child finishes, so a child's tokens come from the
`tokens` field ziro saves in its `spawn_record` result first. A run on a ziro build
without that field shows `child_tokens: null`.

## Known limits

- Every trial installs ziro's dependencies from PyPI (about 20 s on
  django__django-11099, after a 50 s image setup). shortcut: no cached image layer,
  add one if install time starts to matter.
- SWE-bench tasks cap each container at 1 CPU and 4 GB (`task.toml`), so `-n 1` on a
  host with under 8 GB free. Both arms then also run on the same resources.
- The container needs network access for PyPI and the model API.
- A local SWE-bench image is several GB. A full Verified run needs far more disk
  than a laptop has; use `--env daytona` or another cloud environment for that.
