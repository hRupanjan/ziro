---
name: deep-research
description: A general problem-decomposition and research method. Use whenever a question is too broad, multi-part, or uncertain to answer in one shot — "research X", "tell me everything about Y", "how does Z work", "should we A or B", or any task that needs evidence gathered from several places and funneled into one grounded conclusion. Breaks the problem into sub-questions, routes each to the right tool (knowledge base, web, shell, subagents), verifies findings, and synthesizes a single cited answer.
---

# Deep Research

A repeatable method for taking **any** open-ended problem, splitting it into
answerable pieces, gathering evidence for each piece with the tools this agent
actually has, checking that evidence, and **funneling** the pieces back into one
conclusion that is traceable to its sources.

The shape is a funnel: **one fuzzy question → many sharp sub-questions → many
findings → verified findings → one grounded answer.** Width in the middle (broad,
parallel gathering) is what makes the final point trustworthy.

## When to use

- "Research X", "tell me everything about Y", "give me a report on Z".
- A question with several parts, or where one part depends on another.
- A decision needing evidence ("should we use A or B", "is X safe to do").
- "How does <feature> work in this system" — decompose across the codebase.
- Any time a single search or a single guess would be thin or unverifiable.

If the question is **underspecified** (e.g. "what should I buy" with no budget,
use-case, or constraints), ask 2–3 sharp clarifying questions first, then research.
Researching the wrong question wastes the whole funnel.

## The tools you funnel through

Map every sub-question to a tool before gathering. These are the actual tools in
this codebase — names are exact.

| Tool | Tier | Use it to… |
|---|---|---|
| `search_rag(query)` | core | Search indexed documents (the "docs" collection) — the primary evidence source. |
| `search_skills(query)` | core | Find a specialized skill/method for the domain before reinventing one. |
| `load_skill_ref(skill_name, filename)` | core | Pull a skill's reference/script file on demand (this skill ships several — see below). |
| `save_memory(content)` | core | Persist a durable fact you'll want in later sessions (not scratch notes). |
| `search_tools(query)` | meta | Discover deferred tools by capability ("fetch url", "run command"). |
| `load_tools(names)` | meta | Activate a deferred tool for this thread before calling it. |
| `list_tools(namespace)` | meta | Browse all tools by namespace when search is too narrow. |
| `unload_tools(names)` | meta | Drop a tool you're done with to free context. |
| `web_fetch(url)` | deferred (`webfetch`) | Read an external http/https page. Load via `load_tools(["webfetch:web_fetch"])` first. May be disabled per agent. |
| `run_shell(command, cwd?)` | deferred (`shell`) | Inspect files, grep a repo, run a script. Human-approved; may be disabled. Load via `load_tools(["shell:run_shell"])`. |
| `spawn_subagent(agent_id, task)` | deferred (`subagent`) | Delegate one self-contained branch of the funnel to an isolated child; get back one concise result. |
| `dispatch_subagents(tasks)` | deferred (`subagent`) | Fan out independent branches **in parallel**; `tasks=[{agent_id, task}, …]`. |
| `get_subagent_transcript(run_id)` | deferred (`subagent`) | Pull a child's full transcript only if its compact result wasn't enough. |

Deferred tools (`webfetch`, `shell`, `subagent`) are **not bound** until you
`load_tools([...])` them, and some are turned off per agent — if `search_tools`
doesn't surface one, that path is unavailable; route around it and say so.

## The method

Work the phases in order. Phases 3–5 loop: gather → verify → find the next gap,
until the sub-questions are answered or provably unanswerable.

### Phase 1 — Frame

State, in one sentence, the actual question and what a complete answer looks like
(its scope, and the form: explanation, comparison, recommendation, report).
Note any constraints the user gave. If underspecified, ask now — don't guess.

### Phase 2 — Decompose

Break the question into **2–6 sub-questions** that are each independently
answerable. Good sub-questions are MECE (mostly non-overlapping, together covering
the whole), and ordered so that dependencies come first (answer "what is X" before
"is X better than Y"). Write them down — they are the funnel's middle layer and the
checklist you close out in Phase 6.

→ Detail, patterns, and stop-rules: `load_skill_ref("deep-research", "decomposition.md")`.

### Phase 3 — Plan tool routing & gather

For each sub-question, pick the cheapest tool that can answer it, then gather.

- **Check for a method first.** `search_skills` for the domain — a specialized
  skill may already encode the approach. Load its refs rather than improvising.
- **Internal knowledge → `search_rag`.** Run it **once per sub-question** with
  focused terms; never bundle all sub-questions into one query. Vary wording and
  re-search if the first hits are weak.
- **Codebase/system facts → `shell:run_shell`** (grep, read files, run a check) —
  load it first; it may need approval.
- **External facts → `webfetch:web_fetch`** — discover with `search_tools("fetch url")`,
  load, then fetch specific URLs.
- **Wide or parallel branches → subagents.** When sub-questions are independent and
  each needs its own digging, `dispatch_subagents([...])` to research them
  concurrently (e.g. delegate to `scout`); use `spawn_subagent` for a single deep
  branch. Each child returns one grounded result — keeps your context lean.

→ Routing decision table, the discovery loop, and subagent recipes:
`load_skill_ref("deep-research", "tool-routing.md")`.

### Phase 4 — Verify

Do not trust a single hit. For each load-bearing claim:

- Confirm it is **grounded** in a returned source, not your prior assumption.
- Seek a **second** source or a corroborating search; flag claims that rest on one.
- Actively try to **refute** the claim — search for the counter-case. A claim that
  survives a refutation attempt is far stronger than one merely found.
- Mark each finding's confidence: **solid** (multiple grounded sources),
  **tentative** (one source), or **unknown** (no source — keep it out of the answer).

→ Adversarial verification technique and a confidence rubric:
`load_skill_ref("deep-research", "verification.md")`.

### Phase 5 — Loop or stop

After a gathering pass, ask: which sub-questions are now **solid**? Which are still
open? Re-enter Phase 3 for the open ones with sharper queries or a different tool.

**Stop** when every sub-question is solid/tentative, or when a sub-question is
provably unanswerable with available tools (knowledge base empty, web disabled,
no source exists). Don't loop forever — name the gap and move on. A bounded answer
with honest gaps beats an unbounded search.

### Phase 6 — Funnel (synthesize)

Collapse the verified findings back up into **one** answer. This is the narrow end
of the funnel: every sub-question's result becomes a section or a sentence, and the
sections combine into a single conclusion that directly answers the Phase 1
question. Lead with the answer; support it with the decomposed findings; cite which
source each finding came from; state remaining gaps plainly.

→ Funneling techniques and output templates (report / comparison / recommendation):
`load_skill_ref("deep-research", "synthesis.md")`.

## Output contract

- **Answer first** — 2–4 sentences that directly resolve the framed question.
- **Findings** — one section per sub-question, in the dependency order from Phase 2.
- **Evidence** — for each finding, where it came from (document name / URL / file /
  subagent), and its confidence if not solid.
- **Gaps** — what could not be determined and why (which tool was missing/empty).
- Keep it proportional: a small question gets a tight answer, not a forced report.

## Worked example — "How does authentication work in this system?"

1. **Frame:** explain the end-to-end auth flow of *this* codebase.
2. **Decompose:** (a) how does login/credential check work? (b) how are sessions/
   tokens issued & stored? (c) how is authorization/roles enforced on requests?
3. **Route & gather:** `search_skills("authentication")` → none specialized;
   `search_rag("authentication login flow")`, then `search_rag("session token
   storage")`, then `search_rag("authorization roles permissions")`; thin on (c) →
   `load_tools(["shell:run_shell"])` and grep the repo for the middleware.
4. **Verify:** cross-check the token-expiry claim against the actual code, not just
   a doc; mark (b) solid (doc + code agree), (c) tentative (one file read).
5. **Funnel:** Answer-first paragraph, then three sections (login → session → authz),
   each citing its doc/file, plus a gap note if role config wasn't found.

## Reference files (load on demand)

- `decomposition.md` — how to split a problem: question types, MECE, dependency
  ordering, breadth/depth sizing, and when to stop decomposing. Read in Phase 2.
- `tool-routing.md` — the sub-question → tool decision table, the
  `search_tools`→`load_tools`→call discovery loop, and `spawn_subagent` /
  `dispatch_subagents` fan-out recipes. Read in Phase 3.
- `verification.md` — adversarial claim-checking, source grounding, the
  solid/tentative/unknown confidence rubric, and handling conflicting sources.
  Read in Phase 4.
- `synthesis.md` — funneling decomposed findings into one conclusion, citation
  discipline, and output templates (report, comparison table, recommendation).
  Read in Phase 6.
</content>
</invoke>
