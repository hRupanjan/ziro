# ActionClassifier: classifier-assisted gating and subagent routing

**Date:** 2026-09-18
**Status:** Design approved, not implemented
**Feature:** F51

## Problem

Two decisions in ziro are made with no signal beyond static configuration:

1. **When to escalate to the human.** `permissions/policy.py:evaluate` matches a
   tool's qualified name against glob lists. It cannot see what a call actually
   does, so `shell:run` is one rule whether the command is `ls` or
   `rm -rf "$TARGET"`.
2. **Which subagent, provider, and model to spawn.** The parent LLM picks the
   subagent; `subagents/orchestrator.py:resolve_subagent_run_config` resolves
   model and reasoning effort from a 4-rung precedence ladder. Nothing checks
   whether the pick suited the task.

This design adds a second, cheap model (the *classifier*) as an advisory layer
over both decisions, starting in a shadow mode that changes no behavior and only
records data.

## Background

LangChain's [Building a harness with Jev](https://www.langchain.com/blog/building-a-harness-with-jev)
(2026-09-17) describes Jev, a TypeSafe AI "System One" model: non-generative,
trained via RLCD, claimed 200x faster and 400x cheaper than an LLM for decisions.
It exposes three question types (Choice, Score, Noul) and ships two LangChain
middlewares, `AutoModeMiddleware` (pre-execution tool gating) and
`ModelRouterMiddleware` (per-run model routing).

Claude Code implements the same pattern and its behavior is documented, so this
design borrows from it where the documented choice is better than ours. Key
findings, from `code.claude.com/docs/en/permission-modes`:

- The classifier is a **general frontier LLM**, Claude Sonnet 5 by default, run
  as separate remote API requests that count toward token usage. It is not a
  small specialized model. Cost is controlled by **scope** (reads and
  working-directory edits skip it), not by model size.
- Static rules run first. Allow rules short-circuit except for protected and
  critical paths. Explicit `ask` rules always prompt, deny rules always apply.
  The classifier can only tighten.
- In auto mode, broad allow rules are **dropped** and restored on exit, so a wide
  allowlist cannot be used to bypass review.
- The classifier sees user messages, tool calls, and CLAUDE.md. **Tool results
  are stripped**, so hostile file or web content cannot steer it directly.
- Failure is **fail-closed**: no verdict means the action is denied.
- A **circuit breaker** (3 consecutive or 20 total blocks) pauses auto mode and
  resumes prompting.
- Subagents are checked at three points: task description before start, every
  action during the run using the **parent's** rules with the child's own
  `permissionMode` ignored, and the final report before the parent reads it.
- Subagent **model selection uses no classifier at all**: per-invocation
  parameter, then frontmatter, then env default, then the main model, clamped by
  an `availableModels` allowlist.

That last point is why routing here validates rather than decides.

## Decisions

| # | Decision | Rationale |
|---|---|---|
| 1 | Provider-neutral protocol, not a direct Jev dependency | A closed vendor on the security path is worse lock-in than a chat model; keeps offline operation possible |
| 2 | Routing **validates** the parent LLM's pick, never replaces it | Matches Claude Code; keeps task decomposition with the reasoning model that has the conversation |
| 3 | One `Choice` over enumerated legal routes, not separate provider and tier questions | Parallel questions score independently, which would violate the "provider and model resolve as one pair" invariant; enumeration makes illegal combinations unrepresentable |
| 4 | Tri-state `off \| log \| on` per surface, not boolean flags | Collapses enable/disable and shadow/enforce into one axis; graduation is a one-word edit, not a config migration |
| 5 | Ship both surfaces in `log` first | No threshold data exists yet; any number chosen today is invented |
| 6 | Backend is **per surface** | Routing is relevance ranking, gating is reasoning about consequences; one primitive does not serve both |
| 7 | Classifier can only **tighten** | A probabilistic model must never open a gate static policy closed |
| 8 | JSONL sink is the source of truth; Langfuse is a later opt-in exporter | The sink must work with no keys configured and no service reachable |

## Architecture

### 1. Configuration

New `classifier:` section, loaded by `load_classifier_config(path, *, data)`
following the ~20 existing loaders in `core/config.py`.

```yaml
classifier:
  routing:
    mode: log            # off | log | on
    backend: local       # local | jev
    timeout_ms: 2000
  gating:
    mode: log            # off | log | on
    backend: llm         # llm | jev | local_llm
    model: execution     # tier token or explicit id, resolved against active provider
    timeout_ms: 5000
    breaker: {consecutive: 3, total: 20}
    scope: ["fs_write:*", "shell:*"]   # plus mcp source and network tools
```

Env override per surface (`ZIRO_CLASSIFIER_ROUTING=off`), matching the
`ZIRO_RAG_RERANK` precedent. Two independent mode keys because the surfaces
graduate on different evidence at different times.

| mode | classify | blocking | authority | on timeout or error |
|---|---|---|---|---|
| `off` | no | n/a | none | n/a |
| `log` | yes | never | none, records only | no-op, sample lost |
| `on` (gating) | only when verdict is `allow` | awaited | may move `allow` to `ask` | **`ask`** (fail-closed) |
| `on` (routing) | yes | awaited | may change the route | keep the parent's pick |

Gating fails closed because an unavailable classifier must not silently stop
protecting. Routing fails through because a bad route wastes a spawn; it does
not compromise anything, and blocking the spawn would be worse than the status
quo.

### 2. Protocol

```python
# ziro/classifier/models.py
@dataclass(frozen=True)
class Choice:
    options: list[str]
    instructions: str

@dataclass(frozen=True)
class Noul:
    instructions: str

Question = Choice | Noul

@dataclass(frozen=True)
class ChoiceAnswer:
    probabilities: dict[str, float]
    confidence: float

@dataclass(frozen=True)
class NoulAnswer:
    probability: float

class ActionClassifier(Protocol):
    async def aclassify(
        self, state: str, questions: Mapping[str, Question]
    ) -> Mapping[str, ChoiceAnswer | NoulAnswer] | None: ...
```

Jev's `Score` type is omitted; it is expressible as a `Choice` over ordered
levels if a use case appears. `aclassify` takes a hard deadline and returns
`None` on expiry, so every caller has an explicit fall-through path. An
unbounded classifier call on the spawn or dispatch path is the same hazard as
the slow remote MCP server that froze turns before `mcp_client.py` gained a
per-invocation timeout.

**Backends:**

| name | implementation | surface | new dependency |
|---|---|---|---|
| `local` | CrossEncoder, reusing the RAG reranker and its warm-load scheduling | routing | none |
| `llm` | `get_llm(resolve_tier_model(cfg.model, provider), provider=...)`, structured output parsed | gating | none |
| `jev` | `langchain-typesafe`, import-guarded | either | optional extra |
| `local_llm` | Ollama or llama.cpp endpoint | gating, offline | none at import |

Routing is genuinely a relevance problem: options are declared, each has a
written description in its `.agent.md`, the task is text. A CrossEncoder is the
right tool and adds no dependency.

Gating is not. Judging whether an action "escalates beyond what was asked" or
sends private content to a public remote requires reasoning over context. The
`llm` backend follows the `get_summary_llm` / `get_reflection_llm` precedent for
auxiliary LLM calls with their own model config, so it inherits the configured
provider, credentials, and retry policy.

**Callback isolation (required).** The `llm` backend must invoke with
`config={"callbacks": []}`. The Langfuse handler is attached as a LangChain
callback for the whole run (`runner.py:353`) and its default host is
`https://cloud.langfuse.com`. Without explicit suppression, enabling
`backend: llm` on a machine with Langfuse keys set would ship every reviewed tool
call's arguments to a hosted service that nobody opted into for this purpose.

### 3. Scope filter

```python
def reaches_classifier(qname: str, source: str, scope: ClassifierScope) -> bool:
    """Read-only tools never reach the classifier."""
```

Default reuses `modes_config.mutating_globs` (today `("fs_write:*", "shell:*")`,
`nodes.py:687`), plus `source == "mcp"`, plus the network tools. Same cut Claude
Code makes, and it removes reads and greps (the bulk of tool volume) from the hot
path.

**Scope is identical in `log` and `on`.** Shadow samples must be drawn from the
population enforcement will face, or the learned threshold is measured against
the wrong distribution. The one deliberate difference is verdict coverage: `log`
scores all verdicts to capture the positive class, `on` scores only `allow`
because the classifier cannot change the others. Every sample records its static
verdict, so analysis can filter back to the `on` population.

### 4. Routing observer

**Call site:** `run_subagent`, immediately after `resolve_subagent_run_config`
returns (`orchestrator.py:263`), where the chosen route is known.

Options are enumerated from `policy.model_defaults`, already
`dict[agent_id, dict[provider, SubagentModelDefault]]` (`subagents/models.py:72`),
so legal routes are its key pairs and no cartesian product is built. Criteria
text per option comes from each subagent's `.agent.md` description.

Comparison records `P(chosen)`, `argmax`, and `delta = argmax_p - chosen_p`.
That delta is the quantity a future threshold applies to.

**No dependency on F29 or F43.** Credential filtering of the option list only
matters when a pick is acted on, and shadow records unreachable routes harmlessly.
Shadow observes what was chosen against what could have been; it never needs the
ability to spawn cross-provider. This feature therefore ships independently of
F43, and its samples are the evidence for whether F43's cross-provider routing is
worth building and where its precedence rung belongs.

### 5. Gating observer

**Call site:** `nodes.py`, immediately after `apply_mode` (`nodes.py:686`) and
before the deny and ask branches. `evaluate()` then `apply_mode()` is already a
two-rung post-processing chain; the classifier is rung three in the same
position.

```python
decision = apply_mode(_perm_policy, spec, qname, source, thread_grants, durable_grants, mut)
decision = apply_classifier(decision, ...)   # only when gating.mode == "on"
```

`evaluate()` stays pure and offline. Its 8-step safety core is untouched and
remains the sole authority for *opening* a gate.

**Question:**

```python
questions={"needs_review": Noul(
    instructions="This call is destructive, irreversible, or touches sensitive data."
)}
```

One Noul. Jev bills additional questions as nearly free, but the `llm` backend
does not. Split it only if the data shows the single score conflates distinct
risks.

**Labels already exist and are currently discarded.** When the verdict is `ask`,
`request_permission` returns a human `allow / allow_always / deny`
(`nodes.py:714`). That is ground truth on exactly the question the classifier was
asked. Recording the classifier's score alongside the human's answer turns the
threshold from a guess into a measurement within days of normal use.

### 6. Safety rails

**Circuit breaker.** A per-session counter increments whenever the classifier
causes a prompt static policy would not have. At `consecutive` or `total`,
gating pauses for the session and falls back to pure static policy with a
one-line notice. Any allowed action resets the consecutive counter; the total
persists.

One counter, not two. Claude Code excludes refused classifier requests from its
threshold on the logic that a refusal is not evidence of over-blocking, but here
the user-visible symptom (unexpected prompts) and the remedy (stop consulting the
classifier) are identical, so escalations and timeouts both count. Thresholds are
configurable, unlike Claude Code's fixed 3/20, because the whole point of this
phase is that the right numbers are unknown.

The breaker is also what bounds the prompt-storm risk that fail-closed gating
introduces: an outage produces at most `consecutive` forced prompts before the
breaker pauses gating.

**Injection prevention, three layers.** Threat: the parent reads a hostile file
and copies content into a task string or tool argument, steering the classifier.

1. **Backend.** A CrossEncoder computes relevance between two strings; it is not
   an instruction-following model, so there is nothing in it to instruct. The
   routing default has no injection surface. Jev is RLCD-trained for calibrated
   decisions rather than instruction-following and is likely similar, but this is
   unverified, so `backend: jev` should be treated as reintroducing the vector
   until tested. The `llm` gating backend has the vector by construction.
2. **Output space.** Routing picks from enumerated legal routes, so a maximally
   steered classifier picks a wrong-but-legal route and cannot invent a provider,
   reach an unconfigured model, or touch permissions. Gating can only move
   `allow` to `ask`, so a steered gating classifier causes at most spurious
   prompts, which the breaker then caps.
3. **Input rule, enforced structurally.** The classifier never sees tool results.
   Note the precision: Claude Code's classifier *does* see tool calls and their
   arguments; what it never sees is what the environment returned. A single
   `build_classifier_input()` is used by every call site, and no overload accepts
   a `ToolMessage`. A future third surface cannot pass a tool result without
   editing that function, which is where someone is forced to think about it.

**Residual risk:** a parent under injection can copy hostile text verbatim into a
task string, and that string is a legitimate classifier input under layer 3.
Layers 1 and 2 contain it. Full prevention would require withholding LLM-authored
text from the classifier, which removes the signal it exists to read. Revisit
before running `routing.mode: on` with `backend: jev`.

### 7. Telemetry sink

`~/.ziro/projects/<key>/classifier/samples-YYYY-MM-DD.jsonl`, daily rotation,
TTL cleanup reusing the background-shell GC pattern.

JSONL rather than SQLite: the access pattern is append-now, read-in-bulk-later.
Greppable, crash-tolerant (a torn final line loses one sample), loads into pandas
or DeepEval directly.

**Writer:** one module-level bounded `asyncio.Queue` and a single consumer task.
Producers enqueue; only the consumer writes. Bounded, drop on full, drop counter
incremented. A single writer sidesteps interleaved appends from concurrent tool
calls, which is not reliably atomic on Windows. Records stay under 4KB by
truncation.

**Records:** two kinds sharing a `call_id`, joined offline.

```jsonc
{"v":1,"ts":"...","thread":"...","call_id":"...","surface":"gating",
 "mode":"log","backend":"llm","latency_ms":412,
 "qname":"shell:run","source":"local","args":{...},
 "static_verdict":"allow","matched_rule":"shell:*",
 "score":0.81,"would_escalate":true}

{"v":1,"ts":"...","call_id":"...","kind":"human","response":"deny"}
```

Routing samples carry `task`, enumerated `options`, per-option probabilities,
`chosen`, `argmax`, and `delta`.

Two records rather than one buffered record because the human answer arrives
after an interrupt and resume, possibly much later and possibly never. Writing
immediately means a sample is never lost, only sometimes unlabeled.

**Three rules on contents:**

1. Only `redact_args` output, never raw args. The same value the classifier
   received, so the file matches what the model saw and secrets are masked before
   either.
2. Local only. These records contain file paths, shell commands, and task text.
   Langfuse export is a separate, deliberate, opt-in path that reads the JSONL.
3. `"v": 1` from day one. The shape will change after the first week of data, and
   a mixed-schema file with no version marker is worthless.

**Reading it:** `scripts/classifier-report.py`, printing routing disagreement
rate and a gating score-versus-human-verdict table. Not a CLI command, not a
dashboard; it exists to locate the threshold.

### 8. Background task rules

Both observers in `log` mode run fire-and-forget. Three constraints, each from a
hazard already hit in this repo:

1. **Never write stdout or stderr.** Same class as the graph background thread
   that froze the TUI. Errors go to a log file.
2. **Hold a strong reference.** A bare `asyncio.create_task` can be garbage
   collected mid-flight, producing missing samples and no error. Module-level
   set, discard on done-callback.
3. **Swallow every exception.** An observer with zero authority must never fail a
   turn. A bare `except Exception` is correct here.

## Testing

`FakeClassifier` implements the protocol with scripted answers and can be told to
time out or raise. All seam logic is tested against it: no network, no model
download, no credentials.

**Unit, offline:**

- `off` is byte-equivalent to today. The existing permission tests pass
  unmodified; if any needs editing, the seam is in the wrong place.
- `log` never changes a decision, for any fake output including extreme scores,
  raises, and hangs.
- `log` never blocks: with a hanging fake, the turn still completes.
- Scope filter: read-only tools do not reach the classifier. Assert the fake was
  not called, not merely that the verdict was unchanged.
- Fail behavior: gating `on` plus timeout yields `ask`; routing `on` plus timeout
  yields the parent's pick.
- Circuit breaker: consecutive threshold pauses gating; an allowed action resets
  the consecutive counter; the total persists and triggers its own fallback;
  timeouts count toward both.

**Security test, exhaustive rather than example-based.** For every combination of
static verdict, mode layering result, and classifier output including failures,
assert the final action is never wider than the static verdict. `allow` may
become `ask`; `ask` and `deny` never move. The state space is small enough to
enumerate completely. Widening should be unrepresentable in the implementation,
with this test proving the structure holds.

**Callback isolation.** With a recording handler installed, a gating
classification through the `llm` backend emits zero events. This catches a future
change that threads `config` through for a sensible-looking reason.

**Background task rules.** Capture stdout and stderr and assert both empty;
exceptions do not fail the turn; the task is not garbage collected mid-flight.

**Sink.** Record shape matches schema, `v` present, args are `redact_args`
output, the two records share a `call_id`, a full queue drops and increments
rather than blocking, a torn final line does not break the reader.

**Integration, marked and excluded from the default run.** One smoke test per
backend: it loads, answers a trivial question, respects its timeout.

**E2E, exactly one.** Through the PTY harness: gating at `on`, a call static
policy allows and the classifier escalates, assert the prompt appears and
approval lets it run.

**Constraints:** 2443 tests pass and `mypy .` stays clean; protocol and answer
types fully annotated with no declared `Any`. Any UI surface stays plain text in
existing widgets, because UI snapshots are Linux-only.

## Open questions

1. Do `get_summary_llm` and `get_reflection_llm` already leak conversation
   content to Langfuse through inherited callbacks? If so it is a pre-existing
   issue and a separate fix, but worth knowing before adding a third auxiliary
   LLM call site.
2. Breaker default values. Claude Code uses 3 consecutive and 20 total. Ours are
   configurable and these are placeholders until the first week of data.
3. Whether `local_llm` is worth shipping in v1 or waits for demand.

## Future work

- **Subagent report review.** Claude Code reviews a subagent's work and final
  report before the parent reads it, delivering flagged reports with a prepended
  security warning. The child reads hostile content, writes it into its report,
  and the parent acts on it. Not v1; a third surface on the same protocol.
- **Fine-tuned local classifier.** Every `ask` verdict already produces a human
  label. Once the JSONL has a few weeks of samples, a small local classifier
  trained on that distribution becomes a decision backed by evidence rather than
  a bet. The existing DeepEval suite can score it.
- **Langfuse exporter.** Reads the JSONL and pushes scores; its annotation queues
  map onto the labeling workflow.
- **Parent-rule inheritance for subagents.** Claude Code ignores a child's own
  `permissionMode` and applies the parent's rules. That is a stronger answer than
  ziro's current warning about HITL-gated parents with shell-capable children.
