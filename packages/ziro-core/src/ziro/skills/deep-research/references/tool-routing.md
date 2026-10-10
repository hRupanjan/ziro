# Tool routing — sending each sub-question to the right tool

Once you have sub-questions (Phase 2), route each to the cheapest tool that can
answer it, then gather. Tool names here are exact.

## Routing decision table

| If the sub-question is about… | Route to | Notes |
|---|---|---|
| A method/approach that might already exist | `search_skills(query)` then `load_skill_ref(...)` | Always check first — don't reinvent a documented method. |
| Indexed documents / knowledge base | `search_rag(query)` | One focused query per sub-question. The default evidence source. |
| This codebase / filesystem / a quick check | `shell:run_shell(command, cwd?)` | Grep, read, run. Load first; human-approved; may be off. |
| An external web page / live docs | `webfetch:web_fetch(url)` | Discover → load → fetch specific URLs. May be off. |
| An independent, self-contained branch | `spawn_subagent` / `dispatch_subagents` | Isolated context; returns one concise grounded result. |
| A durable fact worth keeping for later | `save_memory(content)` | Only durable facts, not scratch notes. |

Cheapest-first: prefer `search_rag` over a subagent over the web. Escalate only when
the cheaper tool comes back thin.

## The deferred-tool discovery loop

`webfetch`, `shell`, and `subagent` tools are **deferred** — registered but not bound
until you activate them. The loop:

1. `search_tools("fetch url")` / `search_tools("run command")` — find the qualified
   name (e.g. `webfetch:web_fetch`, `shell:run_shell`).
2. `load_tools(["webfetch:web_fetch"])` — activate it for this thread.
3. Call the tool.
4. `unload_tools([...])` when done with it, to free context, if you loaded many.

If `search_tools` returns nothing for a capability, that tool is **disabled for this
agent**. Don't fake it — route to another tool or record the gap in the answer.
`list_tools("")` browses every namespace when keyword search is too narrow.

## search_rag technique

- **One sub-question per call.** Bundling ("auth and sessions and roles") dilutes the
  semantic match. Separate calls, separate findings.
- **Vary the wording.** If the first query returns weak hits, re-search with
  synonyms or a narrower phrase before concluding the KB is empty.
- **Note the source** each hit comes from (document name in metadata) — you need it
  for citations in Phase 6.

## run_shell technique

- Use it to *ground* claims about the system: `grep` for a symbol, read the actual
  file, run a one-line check — rather than trusting a doc alone.
- It is gated by human approval and may time out; keep commands targeted and
  read-only where possible. If denied/disabled, fall back to `search_rag` and note it.

## Subagent fan-out recipes

Subagents give **context isolation**: each child digs in a fresh context and folds
back one compact result, so your main thread stays lean. Use them when sub-questions
are independent and each needs real work.

- **Parallel breadth** — independent sub-questions at once:
  `dispatch_subagents([{ "agent_id": "scout", "task": "<sub-question 1, fully self-contained>" }, { "agent_id": "scout", "task": "<sub-question 2 …>" }])`.
  `scout` is the shipped research subagent (rag + skills, deep-research-scoped). Each
  task must carry everything the child needs — it shares none of your context.
- **Single deep branch** — one sub-question that needs sustained digging:
  `spawn_subagent("scout", "<task>")`.
- **Need the full reasoning** — if a child's compact result isn't enough, pull its
  transcript with `get_subagent_transcript(run_id)` (use sparingly; it's capped).
- **Limits.** Fan-out is gated per agent (it may be disabled, capped, or depth-1 so a
  child can't spawn its own children). If `dispatch_subagents` isn't available, run
  the branches sequentially yourself.

## Cost discipline

Every tool call spends context and latency. Route to the cheapest tool that answers
the sub-question, run independent branches in parallel, and unload tools you're done
with. Breadth in gathering is good; redundant gathering is not.
</content>
