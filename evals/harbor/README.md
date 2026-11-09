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

# install check only: no model calls, no key needed
PYTHONPATH=. $H run -d swebench-verified -i django__django-11099 \
  -a evals.harbor.ziro_agent:ZiroAgent -m anthropic/<model> \
  --install-only --skip-credential-checks -n 1 -y

# subagents on vs off, same model, same tasks, 3 trials each
for arm in true false; do
  PYTHONPATH=. $H run -d swebench-verified -i '<glob>' \
    -a evals.harbor.ziro_agent:ZiroAgent -m anthropic/<model> \
    --ak subagents=$arm -k 3 -n 1 --env-file .env \
    -o jobs --job-name subagents-$arm -y
done
uv run python evals/harbor/report.py jobs/subagents-true jobs/subagents-false
```

Run from the repo root (`PYTHONPATH=.` makes `evals.harbor` importable). `-m` takes
`anthropic/`, `openai/` or `openrouter/` followed by the model id, and the matching
`<P>_API_KEY` must be in the environment or the `--env-file`.

Agent options (`--ak`): `subagents=false` writes a user-layer
`agents/coder/settings.yaml` with `subagents.enabled: false`; `python=3.12` picks the
interpreter ziro runs on.

## Report

`report.py` prints one row per trial (reward, exit code, agent seconds, spawn calls,
subagent runs and how each ended, parent, child and total tokens) and a summary per
job: mean reward, pass@k and pass^k over the trials of each task, step-limit hits,
errors, mean tokens and spawns, and how many trials delegated at all.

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
