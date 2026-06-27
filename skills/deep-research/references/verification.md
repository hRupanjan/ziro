# Verification — making findings trustworthy before they enter the answer

Gathering finds candidate facts. Verification decides which ones are load-bearing
enough to put in the conclusion. Skip this and the funnel narrows to a confident
wrong answer.

## Grounding — the first check

For every claim you're about to use, point to the **returned source** it came from
(a `search_rag` hit, a fetched page, a file read by `run_shell`, a subagent result).
If you can't point to one, the claim is a prior assumption, not a finding — drop it
or go get a source.

## Corroboration — the second source

A claim resting on a single hit is **tentative**. For anything load-bearing
(a number, a safety claim, a decision driver), get a second independent source:
re-run `search_rag` with different wording, fetch a second page, or read the actual
code with `run_shell` to confirm a doc. Two independent sources that agree → solid.

## Adversarial check — try to refute it

The strongest move: actively search for the **counter-case**. Query for "X
limitations", "X failure", "when X is wrong", read the code path that would
contradict the doc. A claim that survives a genuine refutation attempt is far
stronger than one that was merely found. This catches the plausible-but-false
finding that single-source gathering rewards.

Delegating refutation works well: `spawn_subagent("scout", "Find evidence that
<claim> is false or limited")` gets an independent, isolated skeptic.

## Confidence rubric

Tag every finding before synthesis:

- **Solid** — grounded in ≥2 independent sources that agree, or in the authoritative
  source (the actual code/config for a system claim). Safe to state plainly.
- **Tentative** — one grounded source, not contradicted. State it *with* its
  hedge ("per <source>, …") so the reader knows it's single-sourced.
- **Unknown** — no source, or sources conflict and can't be resolved. **Keep it out
  of the conclusion.** Report it as a gap instead.

## Conflicting sources

When two sources disagree: don't average them. Prefer the more authoritative
(primary code/config over a summary doc; dated/specific over vague). If you can't
resolve it, say so explicitly and present both — a stated conflict is a real finding,
a hidden one is a future bug.

## Stop condition

Verify until each sub-question is solid or tentative, or provably unknown. Don't
spin: a tentative finding honestly labeled is a valid result. The goal is a
*calibrated* answer — confident where the evidence is, hedged where it isn't, silent
where there's nothing.
</content>
