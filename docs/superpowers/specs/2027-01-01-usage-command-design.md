# `/usage`: token and cost stats (F62)

Status: draft for approval (2027-01-01).
Issue: [#334](https://github.com/hRupanjan/ziro/issues/334).
Follows: #208 (Claude prompt caching, which made cache reads worth showing). Independent of
provider login (F61): either can ship first.
Code paths are relative to `packages/ziro-core/src/ziro/` unless they start with `packages/`,
`apps/` or `tests/`.

## 1. Goal

Type `/usage` and see how many tokens ziro used: in this chat, today, and over time. A bar shows how
much came from the cache, how much was new input and how much was output. So a user can see which
chats and models use up their tokens, and whether caching helps.

### Requirements

- R1. Every model call ziro makes is counted: chat replies, subagents, background jobs, summaries,
  titles, memory, side questions, prompt hooks and model-based guardrails.
- R2. `/usage` works in the TUI and the REPL, also while a reply is running. `ziro usage` prints the
  same numbers in a terminal, and `--json` prints them for scripts.
- R3. Cost is shown only when the provider reports it. Otherwise the cell is blank. Ziro never
  estimates a cost.
- R4. A call whose provider reports no token counts is shown as "not reported", never as zero.
- R5. Only counts are stored. No message text, tool names, file names or keys.
- R6. Recording never fails or changes a reply. At worst, a locked file delays it by one second.
- R7. Deleting a chat keeps its counts in the totals.
- R8. The SDK only tells its host about usage. It stores nothing and shows nothing. The ziro CLI is
  one host and gets its numbers the same way as any other.

### Non-goals

Budgets, spending alerts, charts over time, a price list, subscription quota left, sending usage
anywhere, and filling in history from before this ships. Old history cannot be filled in correctly:
shortened and deleted chats lost their counts, and background calls were never saved.

### What would make this a failure

- A number that looks right and is not, such as an unknown count shown as 0.
- A provider that worked before and now refuses requests, because ziro asks for token counts.
- A reply that stalls or fails because the usage file is locked, full or broken.

## 2. Approaches

1. **Report each model call to the host as it ends** (picked). The SDK calls a function the host
   passed in. The CLI's function writes one row per call. Complete from the day it ships.
2. **Add up the saved chats.** No new storage, and it covers some old chats. It undercounts:
   compaction and deletion remove messages, and background calls are not in a chat.
3. **Let the SDK write the file itself**, behind a switch. Less code, but an app would get a file it
   did not ask for instead of the numbers, and could not send them to its own database.
4. **Use the existing `agent.events`.** It drops events when a listener is slow, which is fine for
   progress and wrong for counts. It also carries tool and turn events only, and knows nothing of
   calls made outside a turn.
5. **Read the numbers from Langfuse.** Only works for users who set it up, and sends data away.

## 3. Decisions

- **D1.** Cost comes only from the provider. In the first version that is OpenRouter. Its docs define
  `usage.cost` as the amount charged to the account, in credits (1 credit is 1 US dollar). Another
  provider is added once its docs confirm the field and the currency. (Owner decision: blank when
  not reported.)
- **D2.** One bar, over the whole selected period. (Owner decision: a bar, not only numbers.)
- **D3.** One file per ziro home, shared by all projects, next to the other per-user data.
- **D4.** The SDK notifies, the host decides. It follows the `secret_store` pattern: one argument per
  agent, and a process-wide default that the CLI sets. With neither, nothing happens. (Owner
  decision.)
- **D5.** Rows are kept until the user deletes the file. A row is about 150 bytes, so 1,000 calls a
  day is roughly 55 MB a year.

## 4. What the user sees

### 4.1 TUI

`/usage` opens a window, like `/tasks`. Left and right (or a click) change the period, `r` reads the
numbers again and `Esc` closes it. Numbers below are made up.

```
 Usage
 [This chat]   Today   7 days   30 days   All

 ██████████████████████████████████▓▓▓▓░░
 █ Cached 371,000 (86%)   ▓ New input 41,300 (10%)   ░ Output 18,900 (4%)

 46 calls: 31 chat, 12 subagents, 3 background

 Model                                 Cached  New input   Output     Cost
 openrouter/anthropic/claude-haiku-5.5 356,000     34,100   17,200    $0.09
 ollama/qwen3                           15,000      7,200    1,700

 Cost covers 1 of 2 models. The others do not report it.

 ←/→ period      r  refresh      Esc  close
```

- **The bar** is 40 cells, or as wide as the window allows. The three parts add up to all tokens
  used. A part above zero always gets at least one cell. Each part has its own colour **and** its own
  character, so it reads without colour too.
- **Cached** is input the provider read from its cache. **New input** is all other input, including
  input it wrote to the cache. **Output** includes thinking tokens.
- **Percentages** are rounded so that they add up to 100.
- **Models** are listed by total tokens, largest first, as `provider/model`.
- **Cost** is US dollars: two decimals, or four below $0.01. A model whose calls only partly reported
  a cost shows the reported part with a `+`, such as `$0.09+`.
- **The cost line** under the table appears only when at least one model has a cost and another has
  none or a partial one. With no cost at all, the column is left out.

### 4.2 Special cases

| Case | Text |
|---|---|
| Nothing recorded in the period | `No usage recorded for this period.` |
| First use after the upgrade | Adds `Recording started on <date>.` whenever the period begins before it |
| Some calls without counts | `3 calls did not report their tokens, so the totals are too low.` |
| A model with no counts at all | `not reported` in place of its three numbers |
| The file cannot be read | `Usage cannot be read: <reason>.` The chat goes on |

### 4.3 REPL

`/usage` prints the same block for this chat. `/usage today`, `/usage 7d`, `/usage 30d` and
`/usage all` print the other periods. The TUI accepts the same words and opens on that period.
Anything else prints the usage line.

### 4.4 Terminal

`ziro usage [today|7d|30d|all] [--json]`. The default is `30d`. There is no "this chat" here. It
follows `--home`. On an output that cannot show the block characters the bar uses `#`, `=` and `-`.

```json
{
  "period": "30d",
  "since": "2026-12-03T00:00:00+05:30",
  "recording_started": "2027-01-10T09:12:00+05:30",
  "calls": 46,
  "calls_by_kind": {"chat": 31, "subagent": 12, "background": 3},
  "calls_without_counts": 0,
  "input_tokens": 412300,
  "cached_tokens": 371000,
  "cache_write_tokens": 12000,
  "output_tokens": 18900,
  "cost_usd": 0.09,
  "calls_without_cost": 9,
  "models": [
    {"provider": "openrouter", "model": "anthropic/claude-haiku-5.5", "calls": 37,
     "calls_without_counts": 0, "input_tokens": 390100, "cached_tokens": 356000,
     "cache_write_tokens": 12000, "output_tokens": 17200, "cost_usd": 0.09, "calls_without_cost": 0}
  ]
}
```

`cost_usd` is `null` when no call reported one. `input_tokens` is all input, cached included.

### 4.5 Periods

Days are calendar days in the computer's time zone. "7 days" is today and the six days before it.
"This chat" is the open chat and every subagent it started. A fork starts at zero, because the calls
before the fork belong to the first chat.

## 5. Recording

### 5.1 What the host sees

```python
from ziro.usage import UsageEvent

def on_usage(event: UsageEvent) -> None:
    billing.add(event.root_thread, event.model, event.input_tokens, event.output_tokens, event.cost_usd)

agent = create_agent(on_usage=on_usage)
```

A new module, `usage.py`, holds the event and the process default:

- `UsageEvent`, read-only, with the fields in 5.2.
- `set_default_usage_listener(fn)`, for a host that runs one person per process, like the CLI.
  `None` removes it.

Rules for the function:

- An agent's own `on_usage` replaces the default. A call is reported once, to one listener.
- It is called once per finished model call, on whatever thread the call ended, and calls may overlap.
  It must be thread-safe and return quickly. A slow host should queue the work itself.
- It is a plain function. An `async` one is refused with a clear error when it is set.
- If it raises, ziro logs the type of the error, never its text, and the reply goes on.

A call knows its chat but not its user (tested 2027-01-01). So a host that serves several people
passes one `on_usage` per agent, as it already does with `secret_store`.

### 5.2 One event per call

| Field | Content |
|---|---|
| `ts` | End of the call, UTC seconds |
| `thread_id` | The chat, or the subagent's own id. `None` when unknown |
| `root_thread` | The part of `thread_id` before the first `::sub::` |
| `kind` | `chat`, `subagent` or `background` |
| `provider`, `model` | The pair ziro asked for, not the name the server answered with |
| `input_tokens`, `cached_tokens`, `cache_write_tokens`, `output_tokens` | `None` when not reported |
| `cost_usd` | `None` when not reported |

- **Kind.** `subagent` when the id contains `::sub::`. Otherwise `chat` when the call came from the
  graph's `agent` node. Everything else is `background`.
- **Cache numbers** come from the existing `cache_usage` (`llm/cache.py:101`).
- LangChain's `input_tokens` already includes cached tokens for both API styles.

### 5.3 How the SDK notices a call

`build_adapter` (`llm/registry.py:109`) builds every chat, subagent, summary, title, memory and hook
model. It gets the listener next to `secret_store`, which already reaches all of these places, and
attaches a LangChain callback handler to the model it built. `bind_tools` copies keep that model, so
they keep the handler. `AdapterBuild` carries the listener too, so a rebuilt adapter keeps it. The
guardrail judge (`guardrails/backends.py:632`) is built elsewhere and gets the handler there, with the
provider name `guardrail`.

The handler keeps a call's metadata when it starts, reports when it ends, and forgets it on an error.

An adapter the host built and passed as `llm=` reports to the agent's `on_usage` as well. Ziro then
works on a copy with the handler, so the host's own object is not changed and two agents sharing it do
not count each other's calls. The copy keeps the same connection (tested). An adapter class ziro does
not know cannot be reported. It logs one warning.

### 5.4 Calls that do not know their chat

A local test on 2027-01-01 showed that a call made inside a turn carries the chat's id, even when the
caller passes no config, as the summarizer does. Three calls run outside a turn and need the id passed:

- chat titles (`core/thread_titles.py:53`) have it as an argument,
- memory extraction (`memory/extract.py:55`) copies only the Langfuse keys today, and gets a config
  only when the turn has callbacks,
- prompt hooks (`hooks/cc.py:1172`) run in their own thread, which loses it.

The id must not go under `configurable` in these calls. It would change their cache routing key.
It goes in `metadata`.

### 5.5 Two gaps to close first

The same test, against a local fake server, found that a chat turn streams its reply, and there:

1. **OpenAI-style custom providers may report no tokens.** The library asks for counts only on
   OpenAI's own address. The OpenAI adapter must set `stream_usage=True`. Ollama's docs list the
   option as supported. An endpoint that refuses it (a 400 or 422 naming `stream_options` or
   `include_usage`) gets the request again without it, once, and ziro stops asking for the rest of
   the session. This is how the adapter already handles a refused cache key. Those calls then count
   as "not reported".
2. **OpenRouter's cost is dropped.** The library keeps the counts of the last chunk and throws the
   cost away. A small `ChatOpenAI` subclass keeps it, under `ziro_cost` in the reply's metadata. It is
   stored as a one-item list, because the library adds lists together safely when it joins chunks,
   but fails on two different numbers. `CachingChatOpenAI` inherits from it. Outside streaming the
   cost is already present in `token_usage`.

OpenRouter always sends counts and cost, and ignores the option to ask for them.

### 5.6 The CLI's listener

The storage is part of the CLI, not the SDK: `packages/ziro-cli/src/ziro_cli/usage_store.py`. The CLI
sets it as the process default beside `install_secret_store()` in `main.py` and `cli/chat_once.py`.
Background jobs run in the same process and need nothing more. The test and scenario runners do not
set it.

SQLite, `usage.db` in `resolve_user_data_dir()`, created with owner-only access. Several ziro windows
can write at once: WAL mode, one row per event, one short insert each, and a wait of at most one second for a lock.
A failed write is logged once per session and the row is lost. Reading opens the file read-only and
adds up in SQL, in a worker thread in the TUI.

The file holds chat ids, model names and times. It is local data of the same kind as the chat list,
and is never sent anywhere or shown to a model.

## 6. Limits to say out loud

In the guide, in plain words:

- A reply that is stopped or fails is not counted. The provider may still charge for it, and its
  numbers never arrive.
- With your own provider key behind OpenRouter, the cost is OpenRouter's charge. The provider bills
  the rest separately.
- Voice and local guardrail models are not counted.
- The numbers can differ from the provider's bill. The bill is right.

## 7. Tests

All without network.

- **Recording:** one row for a streamed and a plain call in each adapter, with cached, written and
  output tokens. Through `bind_tools`, and through a retry (one row, not two). A missing count is
  empty, not 0. A failed call writes nothing.
- **Cost:** kept from a streamed and a plain OpenRouter reply. Two chunks that both carry a cost do
  not break the reply. Empty for every other provider.
- **Kind and chat:** a turn, a subagent, a nested subagent, a summary, a title, memory, a side
  question, a prompt hook and a background job each land on the right chat and kind.
- **Refused option:** an endpoint that refuses `stream_options` still answers, and is asked once.
- **Never in the way:** a locked, read-only and corrupt file each leave the reply unchanged.
- **Privacy:** a marker in the prompt, the reply and the key is nowhere in the file.
- **SDK:** without a listener nothing is called and no file is created. An agent's listener wins over
  the default. Two agents with one shared `llm=` each get only their own calls. A listener that
  raises leaves the reply unchanged, and its error text is not logged. An `async` listener is refused.
  Subagents, titles, guardrails and a rebuilt adapter report to the agent's listener.
- **Numbers:** periods across midnight and a daylight-saving change, percentages that add up to 100,
  a bar with a tiny part, partial cost, no cost, a deleted chat and a fork.
- **Front ends:** `/usage` in the TUI and the REPL, also during a turn. `ziro usage` with `--json`,
  `--home` and an output that is not UTF-8. Snapshots made on Linux.
- **By hand, before the last PR merges:** one real chat with OpenRouter, compared with its activity
  page. This is a paid call, so it is asked for first.

## 8. Pull requests

| PR | Content | The user sees |
|---|---|---|
| 1 | The two gaps in 5.5 | Nothing new, but the context meter also works with custom providers |
| 2 | The SDK part: `UsageEvent`, `on_usage`, the default, the ids in 5.4, and the SDK page | SDK apps get usage events |
| 3 | The CLI's listener and file | Nothing yet, but history starts |
| 4 | Adding up, `/usage`, `ziro usage`, docs and README | The full feature |

They build on each other in this order. F61 touches the same adapters in its PRs 2 and 4, so the two
features should not change those files at the same time.

## 9. Left to the builder

Names of functions and classes, exact spacing within the sketch, colours from the current theme, and
how the TUI, REPL and terminal share one formatter.
