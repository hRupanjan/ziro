# Decomposition — splitting a problem into answerable sub-questions

The middle of the funnel. A good decomposition is the difference between a thin
guess and a grounded answer. You are converting one fuzzy question into a small set
of sharp ones, each of which a tool can actually answer.

## What makes a sub-question good

- **Answerable by one tool pass.** If you can't name the tool that would answer it
  (`search_rag`, `web_fetch`, `run_shell`, a subagent), it's still too big — split
  again.
- **Self-contained.** It can be handed to an isolated subagent with no extra context
  and still make sense. (This is the test for whether to fan it out.)
- **Falsifiable / checkable.** "Is X faster than Y" beats "tell me about performance".
- **Non-overlapping.** Two sub-questions returning the same evidence is wasted width.

## MECE — the coverage test

Aim for sub-questions that are **M**utually **E**xclusive (don't overlap) and
**C**ollectively **E**xhaustive (together they cover the whole question). After
listing them, ask: *"If I answer all of these, have I answered the original?"* If no
→ a piece is missing, add it. If two cover the same ground → merge them.

## Question-type patterns

Pick the split that matches the shape of the question:

- **"How does X work"** → decompose by *component or stage*: inputs → processing →
  outputs → edge cases. (Auth: login → session → authorization.)
- **"Should we A or B" / comparison** → decompose by *criterion*: cost, performance,
  safety, fit, maintenance — one sub-question per criterion, applied to both options.
- **"Is X true / safe / viable"** → decompose into the *claims X depends on*; verify
  each; the answer is their conjunction.
- **"Tell me everything about Y"** → decompose by *facet*: definition, mechanism,
  uses, limits, alternatives, current state.
- **"Why did X happen"** → decompose by *causal chain*: trace back trigger →
  intermediate → root (pairs well with a five-whys pass).

## Ordering by dependency

Sequence sub-questions so that answers feeding other questions come first. Answer
"what is X" before "is X better than Y"; establish a definition before judging
against it. Independent sub-questions (no ordering between them) are exactly the ones
to run **in parallel** via `dispatch_subagents`.

## Sizing — breadth and depth

- **2–6 sub-questions** is the working range. Fewer than 2 → it wasn't a research
  question, just answer it. More than ~6 → group them into themes and decompose each
  theme in a second layer (a child subagent can own a whole theme).
- **One layer is usually enough.** Recurse only when a sub-question is itself a
  research problem. Don't build a deep tree for a shallow question.

## When to stop decomposing

Stop when every leaf sub-question is answerable by a single tool pass. Over-
decomposition is its own failure: it multiplies tool calls, fragments evidence, and
buries the answer. If two leaves would be answered by the same search, you've gone
one level too deep — merge back up.

## Write them down

Record the sub-question list explicitly. It is (1) the routing checklist for Phase 3,
(2) the verification checklist for Phase 4, and (3) the section outline for the
Phase 6 funnel. Each sub-question maps to exactly one finding and one citation.
</content>
