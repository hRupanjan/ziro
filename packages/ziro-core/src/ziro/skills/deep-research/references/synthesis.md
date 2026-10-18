# Synthesis — funneling decomposed findings into one conclusion

The narrow end of the funnel. You have verified findings, one per sub-question. Now
collapse them upward into a single answer that resolves the Phase 1 question. The
work here is *combination*, not *concatenation*: don't dump the sub-answers in a
row — show how they add up to the conclusion.

## The funnel move

1. **Reassemble in dependency order.** Lay the findings out in the Phase 2 ordering
   (foundations first, judgments last).
2. **Combine, don't list.** Each finding becomes a section or a sentence; the
   sections *together* make the point. State the relationship — "because A and B,
   therefore C" — rather than leaving the reader to connect them.
3. **Lead with the answer.** Resolve the original question in the first 2–4
   sentences. The decomposition is the support, not the headline.
4. **Carry confidence up.** A conclusion built on a tentative finding is itself
   tentative — say so. Don't let a hedge get lost on the way up the funnel.

## Citation discipline

Every load-bearing statement names where it came from: the document name (from
`search_rag` metadata), the URL (from `web_fetch`), the file path (from
`run_shell`), or the subagent that produced it. Findings tagged **unknown** in
verification do not appear in the conclusion — they appear in the gaps section.

## Gaps, stated plainly

Name what you could not determine and why: which sub-question stayed open, which tool
was empty or disabled (KB had nothing, web was off, no source existed). An honest
gap is a finding; a silent one is a defect. A bounded answer with named gaps is more
useful than a complete-looking answer that papers over them.

## Output templates

Match the template to the question type from Phase 2. Keep it proportional — a small
question gets a tight answer, not a forced report.

**Report ("research X", "how does Y work"):**
```
Answer: <2–4 sentences resolving the question>
1. <Sub-question 1> — <finding> (source; confidence if not solid)
2. <Sub-question 2> — <finding> (source)
...
Gaps: <what's unknown and why>
```

**Comparison ("A vs B"):**
```
Answer / recommendation: <which, and the one-line why>

| Criterion | A | B | Source |
|-----------|---|---|--------|
| <crit 1>  | … | … | …      |

Gaps: <criteria with insufficient evidence>
```

**Recommendation ("should we…"):**
```
Recommendation: <do X> — confidence <solid/tentative>
Why: <the 2–3 verified findings that drive it>
Trade-offs / risks: <what argues against, from the refutation pass>
Gaps: <what would raise confidence if known>
```

## Final self-check before answering

- Does the answer directly resolve the **Phase 1** question (not a near-miss)?
- Is every sub-question from Phase 2 accounted for (answered or listed as a gap)?
- Is every load-bearing claim cited and verified?
- Are confidence and gaps honest — nothing stated more firmly than its evidence?
</content>
