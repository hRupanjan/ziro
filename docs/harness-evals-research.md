# Evaluating an agent harness: verified reading list

Research notes for evaluating the ziro harness (not a model). Checked against primary sources on 2026-11-09.
Every claim links to the page that makes it. Anything I could not confirm is listed at the end.

## Summary

The labs treat a benchmark score as a score for model plus harness. Anthropic says it plainly: "When we evaluate 'an agent,' we're evaluating the harness and the model working together" ([Demystifying evals](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)). The same model swings with the scaffold ([SWE-bench Sonnet post](https://www.anthropic.com/research/swe-bench-sonnet)) and even with the sandbox's CPU and RAM limits, by up to 6 points on Terminal-Bench 2.0 ([infra noise](https://www.anthropic.com/engineering/infrastructure-noise)). So the labs pin the scaffold, often a deliberately minimal one (bash plus an edit tool, or bash only), average many trials, and report the harness name. Practices worth copying for ziro:

1. **Hold the model fixed and compare harnesses.** Run ziro and a minimal baseline ([mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) or Harbor's Terminus-2) on the same model, tasks and resource limits. The gap is the harness's contribution.
2. **Many trials, report variance and pass^k.** Labs average 5 to 25 trials per task. For a harness people rely on, pass^k (all k trials succeed) matters more than pass@k.
3. **Start small, split capability and regression suites.** About 20 real queries was enough for Anthropic's first multi-agent evals. Promote capability tasks that saturate into a regression suite that should stay near 100%.
4. **Track cost metrics next to accuracy.** Runtime, tool-call count, tokens and tool errors. Grade the trace, not only the end state, and read transcripts.
5. **Subagents must earn their tokens.** Anthropic's multi-agent system beat single-agent by 90.2% on research, but used about 15x the tokens of chat, and Anthropic says most coding tasks parallelize less well. For ziro, run every orchestration eval twice, subagents on and off, and report score per token.

## Reading list

| Source | Date | Link | Key verified claim |
| --- | --- | --- | --- |
| Anthropic, "Raising the bar on SWE-bench Verified with Claude 3.5 Sonnet" | 2025-01-06 | [link](https://www.anthropic.com/research/swe-bench-sonnet) | Minimal scaffold: short prompt, a bash tool, and a `str_replace_editor` edit tool; the model runs until it decides it is done or hits its 200k-token context. "SWE-bench doesn't just evaluate the AI model in isolation, but rather an entire 'agent' system." Performance "can vary significantly based on this scaffolding, even when using the same underlying AI model." 49% with the upgraded 3.5 Sonnet. |
| Anthropic, "How we built our multi-agent research system" | 2025-06-13 | [link](https://www.anthropic.com/engineering/multi-agent-research-system) | Early eval: "a set of about 20 queries representing real usage patterns." LLM-judge rubric: factual accuracy, citation accuracy, completeness, source quality, tool efficiency, as one call with 0.0-1.0 scores and pass/fail. Human testers "find edge cases that evals miss"; production tracing used to diagnose failures. Opus 4 lead with Sonnet 4 subagents "outperformed single-agent Claude Opus 4 by 90.2%." Agents use about 4x the tokens of chat, multi-agent about 15x; on BrowseComp "token usage by itself explains 80% of the variance." "Most coding tasks involve fewer truly parallelizable tasks than research." |
| Anthropic, "Writing effective tools for agents, with agents" | 2025-09-11 | [link](https://www.anthropic.com/engineering/writing-tools-for-agents) | Eval-driven loop: prototype, evaluate, refine. Tasks need a verifiable outcome; held-out test sets to avoid overfitting. Metrics: "total runtime of individual tool calls and tasks", "total number of tool calls", "total token consumption", "tool errors". |
| Anthropic, "Effective harnesses for long-running agents" | 2025-11-26 | [link](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents) | No formal harness benchmark. Harness design makes the agent verify itself: a JSON list of 200+ features all starting "failing", end-to-end browser testing "as a human user would", and a smoke test at the start of each session. Main failure mode: marking features done without proper testing. |
| Anthropic, "Demystifying evals for AI agents" | 2026-01-09 | [link](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) | Defines task, trial, grader, transcript, outcome. pass@k is at least one success in k trials; pass^k is all k succeeding (75% per trial over 3 trials gives about 42%). Capability evals start low; regression evals "should have a nearly 100% pass rate." "Read the transcripts!" |
| Anthropic, "Quantifying infrastructure noise in agentic coding evals" | 2026-02-05 | [link](https://www.anthropic.com/engineering/infrastructure-noise) | Terminal-Bench 2.0 scores differ by 6 points (p < 0.01) between the most and least resourced setups, with the same model and harness. Recommends a guaranteed allocation plus a separate kill limit (about 3x worked), and skepticism toward gaps under 3 points. |
| Anthropic, Claude 4 launch post | 2025-05-22 | [link](https://www.anthropic.com/news/claude-4) | SWE-bench Verified uses "solely the two tools": bash and a string-replace file editor, over all 500 problems. "High compute" (parallel test-time compute): sample several attempts, drop patches that break visible regression tests, pick with an internal scoring model. |
| Anthropic, Claude Opus 4.6 launch post | 2026-02-05 | [link](https://www.anthropic.com/news/claude-opus-4-6) | SWE-bench Verified "averaged over 25 trials." Terminal-Bench 2.0: "All runs used the Terminus-2 harness, except for OpenAI's Codex CLI," with "1× guaranteed / 3× ceiling resource allocation and 5–15 samples per task." |
| Anthropic, Claude Opus 5 system card | 2026-07-24 | [PDF](https://www-cdn.anthropic.com/c5fbac3f0b1280a933ebd26d3cb8bb9f5bdeaf48/Claude%20Opus%205%20System%20Card.pdf) | Section 8.2: each SWE-bench score is an average over five trials (Verified 96.0%). Section 8.5: FrontierBench v0.1, successor to Terminal-Bench 2.1, run with the mini-SWE-agent harness on a GKE backend. |
| Anthropic, Claude Opus 5.5 page | 2026-09-22 | [link](https://www.anthropic.com/claude/opus) | Terminal-Bench 4.0 footnote: public leaderboard is "5 trials/task, Claude Code harness"; Anthropic's setup reproduces Opus 5 within noise (52.3% vs 51.8%). |
| OpenAI, "Introducing SWE-bench Verified" | 2024-08-13 (per [SWE-bench README](https://github.com/SWE-bench/SWE-bench)) | [link](https://openai.com/index/introducing-swe-bench-verified/) | 500 samples "verified to be non-problematic by our human annotators", from 1,699 annotated samples. Seen via search index only; direct fetch returned 403. |
| OpenAI, GPT-4.1 launch post | unverified | [link](https://openai.com/index/gpt-4-1/) | Footnote: scores "omit 23 of 500 problems whose solutions could not run on our infrastructure", so 477 tasks; 54.6% becomes 52.1% if those count as 0. Seen via search index only; direct fetch returned 403. |
| OpenAI, SWE-Lancer paper | 2025-02-17 | [arXiv](https://arxiv.org/abs/2502.12115) | 1,400+ Upwork tasks worth about $1M. IC tasks graded by "end-to-end tests triple-verified by experienced software engineers"; manager tasks compare picks to real managers. Ships "a unified Docker image"; public split is SWE-Lancer Diamond. |
| OpenAI, MLE-bench paper | 2024-10-09 | [arXiv](https://arxiv.org/abs/2410.07095) | 75 Kaggle competitions. Best setup was o1-preview with the AIDE scaffold, bronze medal or better in 16.9% of competitions. |
| OpenAI, PaperBench paper | 2025-04-02 | [arXiv](https://arxiv.org/abs/2504.01848) | Replicate 20 ICML 2024 papers; 8,316 gradable rubric items co-written with the authors; an LLM judge grades against the rubric. Best: Claude 3.5 Sonnet "with open-source scaffolding", 21.0%. |
| OpenAI, GPT-5-Codex system card addendum | 2025-09-15 | [PDF](https://cdn.openai.com/pdf/97cc5669-7a25-4e63-b15f-5fd5bdc4d149/gpt-5-codex-system-card.pdf) | 7 pages: safety evals, preparedness (bio, cyber CTF and cyber range only), sandbox and network mitigations. It reports no SWE-bench, Terminal-Bench or other agentic coding benchmark and names no harness. |
| OpenAI, Agents SDK tracing | docs | [link](https://openai.github.io/openai-agents-python/tracing/) | "Tracing is enabled by default." Records agent runs, LLM generations, function tool calls, guardrails and handoffs as spans inside one trace per workflow. |
| OpenAI, trace grading guide | not found | [link](https://developers.openai.com/api/docs/guides/trace-grading) | Grades the trace, "the end-to-end log of decisions, tool calls, and reasoning steps", with structured scores or labels, to find where orchestration went wrong. |
| Harbor | repo | [link](https://github.com/harbor-framework/harbor) | "Harbor is the official harness for Terminal-Bench-2.0." Old `laude-institute/harbor` URL redirects here. Has a `swebench` adapter for the 500-task Verified set ([README](https://github.com/harbor-framework/harbor/tree/main/adapters/swebench)). |
| mini-swe-agent | repo | [link](https://github.com/SWE-agent/mini-swe-agent) | About 100 lines of Python for the agent class; "Does not have any tools other than bash"; linear message history; each action is an independent `subprocess.run`. Claims ">74% on the SWE-bench verified benchmark." |
| SWE-bench harness and sb-cli | repo | [SWE-bench](https://github.com/SWE-bench/SWE-bench), [sb-cli](https://github.com/SWE-bench/sb-cli) | Current v5 CLI is `swebench eval`; the old `python -m swebench.harness.run_evaluation` form "still works". Results cache by `run_id` and `instance_id`, so use a new `run_id` per run. Needs about 120 GB disk, 16 GB RAM, 8 cores. |

## Running the benchmarks

### Harbor (Terminal-Bench 2.0, SWE-bench Verified)

From the [Harbor README](https://github.com/harbor-framework/harbor):

```bash
uv tool install harbor        # or: pip install harbor
export ANTHROPIC_API_KEY=<YOUR-KEY>
harbor run --dataset terminal-bench@2.0 \
   --agent claude-code \
   --model anthropic/claude-opus-5-5 \
   --n-concurrent 4
# cloud: add --env daytona (with DAYTONA_API_KEY)
harbor datasets list
```

SWE-bench Verified, from the [swebench adapter README](https://github.com/harbor-framework/harbor/tree/main/adapters/swebench):

```bash
uv run harbor run -d swebench-verified -a <agent_name> -m <model>
```

Custom agent, from [Harbor custom agents docs](https://docs.harborframework.com/agents/custom-agents.md). Two kinds:

- **Installed agent**: subclass `BaseInstalledAgent` (`harbor.agents.installed.base`). Harbor installs and runs your CLI inside the task container. Implement `name()`, `install(environment)` and `run(...)` (decorated with `@with_prompt_template`). Setup that must survive a skipped install goes in `configure()`. Harbor says to prefer this kind. Example: Claude Code.
- **External agent**: subclass `BaseAgent` (`harbor.agents.base`). The loop runs in the Harbor process and drives the container through `BaseEnvironment.exec(...)`. Implement `name()`, `version()`, `setup(environment)` and `run(instruction, environment, context)`. Example: Terminus-2.

There is no separate import-path flag. Pass `module.path:ClassName` to `--agent`/`-a`; the module must be importable by Harbor:

```bash
harbor run -t hello-world/hello-world -a examples.agents.marker_agent:MarkerAgent
# -m for the model, --ak key=value for constructor kwargs, --ae for env vars
```

For ziro, the installed-agent path fits: install the `ziro` CLI and run it headless in the container.

### SWE-bench harness

From the [SWE-bench README](https://github.com/SWE-bench/SWE-bench) and [evaluation guide](https://github.com/SWE-bench/SWE-bench/blob/main/docs/guides/evaluation.md):

```bash
# v5 CLI
swebench eval verified -p <path_to_predictions> --run-id <run_id> -j <num_workers>
swebench report <run_id> -d verified      # re-grade saved logs, no containers
# legacy form, still supported
python -m swebench.harness.run_evaluation \
  --dataset_name princeton-nlp/SWE-bench_Verified \
  --predictions_path preds.jsonl --max_workers 8 --run_id <run_id>
```

Predictions are JSONL, one object per instance:

```json
{"instance_id": "sympy__sympy-20590", "model_name_or_path": "ziro", "model_patch": "diff --git a/..."}
```

Summary lands in `logs/evaluation/<run_id>/results.json`. Cloud grading with [sb-cli](https://github.com/SWE-bench/sb-cli): `pip install sb-cli`, `sb-cli gen-api-key <email>`, set `SWEBENCH_API_KEY`, then:

```bash
sb-cli submit swe-bench_verified test --predictions_path preds.json --run_id <run_id>
```

### mini-swe-agent (baseline)

From the [README](https://github.com/SWE-agent/mini-swe-agent) and [SWE-bench usage doc](https://github.com/SWE-agent/mini-swe-agent/blob/main/docs/usage/swebench.md):

```bash
pip install mini-swe-agent
mini-extra swebench \
  --model anthropic/claude-sonnet-4-5-20250929 \
  --subset verified --split test --workers 4
# debug one instance:
mini-extra swebench-single --subset verified --split test -m <model> -i sympy__sympy-15599
```

Batch mode writes `preds.json`; grade it with sb-cli or the local harness above. The v5 SWE-bench CLI also wraps it: `swebench infer verified -m gpt-5 -o preds -w 8`.

## Unverified / not found

- **openai.com pages returned HTTP 403** to every direct fetch. The SWE-bench Verified and GPT-4.1 claims come from search-index text of those pages, not a direct read. GPT-4.1 says "23 of 500" omitted; it does not print "477" itself. The GPT-4.1 post date is unverified.
- **GPT-5-Codex harness for agentic evals: not found.** The addendum has no coding benchmarks. Search results say later Codex posts (GPT-5.1-Codex-Max) ran Terminal-Bench 2.0 with Codex CLI in Harbor, but I did not open those pages.
- **SWE-Lancer and PaperBench agent scaffolds: unverified.** Only the arXiv abstracts were read. They do not name the scaffold (BasicAgent or IterativeAgent for PaperBench is not confirmed).
- **Trace grading page date: not found.**
- **"Transcript review" in the multi-agent post:** the phrase does not appear. The post says human testers and production tracing; transcript reading is explicit only in "Demystifying evals".
- **Terminal-Bench harness in the Claude 4 post: not named.** Opus 4.6 names Terminus-2; the Opus 5.5 page names Claude Code for Terminal-Bench 4.0. Terminus-2 inside Harbor is named only in the Opus 4.5 and Sonnet 4.6 system cards per search results; I did not open those PDFs.
- **Opus 5 system card quotes** are tight paraphrases. PDF text extraction dropped some small words.
