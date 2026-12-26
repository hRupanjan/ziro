# F52 Modular install: a lean `ziro-core`, a full `ziro`: design

Status: draft for approval (2026-12-25).
Issues: [#201](https://github.com/hRupanjan/ziro/issues/201) (F52),
[#136](https://github.com/hRupanjan/ziro/issues/136) (version pin, slice 1).
Plan: [2026-12-25-f52-modular-install.md](../plans/2026-12-25-f52-modular-install.md).
Related: F57 PRs #289, #291, #292, #293 (move `keyring` out of core), F49
[#199](https://github.com/hRupanjan/ziro/issues/199) (`ziro-acp`, the first
consumer of a lean core), F19d
[binaries](2026-12-25-standalone-binaries-design.md).

## 1. Intent

Someone who embeds the engine should not have to install a vector store, a
Postgres driver and a tracing client to run one agent turn. Someone who runs
`pip install ziro` or `ziro upgrade` should notice nothing.

## 2. What is true today

Measured on 2026-12-25: Linux x86_64, Python 3.12, a clean environment built
from this checkout. Sizes are installed file sizes; each row is what leaves
when only that group is removed.

| Group | Distributions | Saves |
|---|---|---|
| **Everything (`ziro`, no extras)** | 137 | **448 MB total** |
| `rag` | `faiss-cpu`, `onnxruntime`, `tokenizers`, `huggingface-hub`, `langchain-community` | about 180 MB |
| `postgres` | `psycopg`, `langchain-postgres`, `langgraph-checkpoint-postgres` | 28 MB |
| `websearch` | `ddgs` (through `primp`, `lxml`) | 28 MB |
| `langfuse` | `langfuse` (through OpenTelemetry) | 7 MB |
| `anthropic` | `langchain-anthropic` | 4 MB |
| `tui` | `textual` | 4 MB |
| `lsp` | `lsprotocol`, `cattrs` | under 1 MB |
| `keyring` | `keyring` | under 1 MB |
| **All of the above removed** | 73 | **115 MB left** |

The `rag` run measured 188 MB with `pypdf` and `langchain-text-splitters`
included; both stay in the base (4.1).

**The code is almost ready.** Importing every module of both packages with all
of these libraries blocked fails in one engine module:
`rag/retriever.py:14` imports `VectorStore` from `langchain_community` at module
level, and `tools/bootstrap.py:82` imports that module for every graph. With
that single import stubbed, `build_graph` built and a scripted turn ran to its
reply. Everything else is already function-local.

**Three facts that shape the design:**

1. **`ziro upgrade` builds the next release with fixed specs.** `_build`
   installs `ziro==<v> ziro-core==<v>` and no extras (`ziro_cli/cli/upgrade.py`,
   `specs = ...`). The upgrader that runs is the *old* one. If a release made
   `ziro` lean, every existing user who upgraded would lose RAG, web search and
   Postgres, and no new code could prevent it.
2. **The same line already drops extras.** A user who ran
   `/capability add voice-local` has it in `versions/<old>` only; the next
   upgrade builds an environment without it. This is a bug today.
3. **`onnxruntime>=1.27` has no Intel Mac wheel.** `uv pip compile` for
   `x86_64-apple-darwin` finds no solution, so `pip install ziro` cannot
   succeed there at all.

**One bug that a lean core would make permanent:** with embeddings unavailable,
saving a memory fails. `_build_index` (`memory/store.py:51`) attaches the lazy
embedder unless the provider has *already* failed. The dedup search catches the
error and falls back, but the `put` that follows calls the embedder again and
raises `RuntimeError: embeddings unavailable`. Reproduced with `onnxruntime`
blocked; a fresh offline machine takes the same path.

### Corrections to #201

- Torch is gone. The heavy stack is ONNX Runtime plus FAISS.
- `keyring` leaves `ziro-core` with #292 and stays a `ziro` dependency next to
  `cryptography`. F52 does not touch either.
- `langchain-text-splitters` is not RAG-only: the skills keyword index splits
  `SKILL.md` files with it (`sources/skills.py:274`). It stays in the base.
- `pypdf` is used by the bundled `pdf` skill's scripts as well as the indexer.
  It is pure Python and small, so it stays.
- "The install scripts default to `all`" is not enough, because `ziro upgrade`
  does not go through them (fact 1). `all` would also add the guardrail and
  voice stacks, which the scripts do not install today.
- `ziro.capabilities` entry points already load
  (`capabilities/registry.py:_load_entrypoint_capabilities`); only docs are
  missing.

## 3. Requirements

1. `pip install ziro`, the install scripts and `ziro upgrade` from any earlier
   release install the same feature set as today.
2. `pip install ziro-core` runs a full agent turn with none of FAISS, ONNX
   Runtime, psycopg, Langfuse, `langchain-anthropic` or `ddgs` installed.
3. Each removed group has an extra on `ziro-core`, and a feature used without
   its extra names the exact command that adds it.
4. A missing package never surfaces as a bare `ImportError` in the middle of a
   turn.
5. Security and data: a guardrail whose backend is missing blocks; a set
   `DATABASE_URL` without the Postgres extra stops at startup and never falls
   back to SQLite.
6. `ziro==X` always installs `ziro-core==X`, through any installer (#136).
7. `ziro upgrade` keeps the extras the live environment has.
8. `ziro` installs on an Intel Mac, without local semantic search.

Non-goals: a lean CLI (section 4, option B), extras for `tui`, `lsp` or
`keyring`, front-end entry points, uninstalling a capability's packages,
splitting LangGraph, MCP or `langchain-openai` out of the base.

Anti-goals (failure even if it technically works):

- An existing user loses a feature by upgrading.
- Data lands in a different database because a package is missing.
- A guard turns itself off because its library is not installed.

## 4. Approaches

| | Approach | Trade-off |
|---|---|---|
| A | **`ziro-core` becomes lean; `ziro` depends on `ziro-core[standard]`, which is exactly today's set.** | Safe for every upgrade path, because the old upgrader resolves the new `ziro` wheel's dependencies. Embedders and `ziro-acp` get 115 MB. The CLI does not get smaller. |
| B | `ziro` becomes lean; the installers and upgrader pass extras. | The CLI can be small. Every user on an older release silently loses features on upgrade (fact 1), and `pip install -U ziro` does the same. Needs one release that teaches the upgrader first, and still breaks anyone who skips it. |
| C | A third distribution, for example `ziro-lean`. | No breakage and a small CLI. A third name to publish, document and pin, for a need nobody has reported. |

**Recommended: A.** It meets every requirement with no change to the install
scripts, and removes nothing from anyone who types `ziro`. C stays possible
later without undoing A.

## 5. Design

### 5.1 Extras on `ziro-core`

| Extra | Contents |
|---|---|
| `rag` | `faiss-cpu`, `onnxruntime`, `tokenizers`, `huggingface-hub`, `langchain-community` |
| `postgres` | `psycopg[binary]`, `langchain-postgres`, `langgraph-checkpoint-postgres` |
| `websearch` | `ddgs` |
| `langfuse` | `langfuse` |
| `anthropic` | `langchain-anthropic` |
| `standard` | the five above |
| `guardrails-local` | as today, plus `onnxruntime`, `tokenizers` and `huggingface-hub`, which its classifier and model download need |
| `voice-local` | unchanged |
| `all` | `standard`, `guardrails-local`, `voice-local` |

Version bounds move with their dependency, unchanged. `ziro` replaces
`"ziro-core"` with `"ziro-core[standard]"` and keeps its own extras.

In `rag`, `onnxruntime` and `faiss-cpu` carry the marker
`sys_platform != 'darwin' or platform_machine == 'arm64'`. That is what lets
`ziro` resolve on an Intel Mac (requirement 8), where semantic search then
reports itself unavailable like any other missing extra.

### 5.2 One helper for missing extras

`ziro/core/extras.py`:

- `EXTRA_MODULES: dict[str, tuple[str, ...]]`: the modules that prove an extra
  is present, for example `"rag": ("onnxruntime", "faiss", "langchain_community")`.
- `has_extra(extra: str) -> bool`: `find_spec` on each; imports nothing.
- `extra_hint(extra: str) -> str`: `Install it with: pip install "ziro-core[rag]"`.
  On an Intel Mac, for `rag`: `Local semantic search is not available on Intel Macs.`
- `class MissingExtra(RuntimeError)`, raised with the feature name and the hint.

Every use below goes through it, so the wording exists once.

### 5.3 What each group does when absent

| Group | Behaviour without it |
|---|---|
| `rag` | `search_rag` is not bound, even when a `faiss_docs` index exists; one startup notice says so if one does. `python -m ziro.rag.indexer` exits 1 with the hint. Skill search and `load_skill` work (keyword index). Memory uses the documented substring dedup: `_build_index` returns `None` when `has_extra("rag")` is false or the embedder has failed, and a `put` that hits a late embedder failure is repeated without indexing that record. Dedup also compares exact text, so such records are not doubled later. |
| `postgres` | With `DATABASE_URL` set, the store and checkpointer raise `MissingExtra` when the session opens. Never SQLite. |
| `websearch` | With `provider: duckduckgo`, `web_search` is not registered and one startup notice gives the hint. With `searxng` it works; that path uses `httpx`. |
| `langfuse` | With keys set, one startup notice; no tracing. Turns run. |
| `anthropic` | Building the adapter raises `MissingExtra`. The setup wizard and `/model` show that message. |
| `guardrails-local` | Unchanged for Presidio and Llama Guard. `deberta` without `onnxruntime` already blocks whatever `fail_open` says: `_is_missing_dep` in `guardrails/backends.py` finds the `ImportError`. F52 keeps that error in the cause chain and adds the test. |

Startup notices are collected once per process and shown in the first turn's
notices, so an SDK host sees them too. Nothing goes to stdout or stderr from the
graph thread.

### 5.4 Pin the pair (#136)

A custom hatchling build hook in `packages/ziro-cli/hatch_build.py` appends
`ziro-core==<version>` to the wheel's dependencies. Prototyped on a clone:

- the wheel's METADATA has both `Requires-Dist: ziro-core` and
  `Requires-Dist: ziro-core==9.9.9`; a resolver applies both, and the exact pin
  covers `ziro-core[...]` extras too, because it constrains the same project;
- untagged builds pin the matching dev version;
- `pyproject.toml` stays static, so `uv lock --check` still passes and
  `uv sync` still uses the workspace member. A metadata hook (the issue's
  first idea) would make the dependencies dynamic and put a version that
  changes per commit in front of uv.

Editable builds skip the pin.

### 5.5 Upgrades keep extras

Before building, `ziro upgrade` works out which opt-in extras the running
environment has, from a table in `upgrade.py`, `OPT_IN_EXTRAS`: each opt-in extra
of `ziro` and the modules that prove it is installed. The table is not derived
from the capabilities, because an extra need not have one: F60 plans
`ziro[code]` without a capability, and adds `"code": ("pydantic_monty",)`
here when it lands; F56 adds `"harness": ("acp",)`. A test compares the table with the extras in `ziro`'s
`pyproject.toml` (all but `all`), so a new extra without an entry fails the
build. The extras found are added to the new specs: `ziro[voice-local]==X`. The spaCy language model installs as a package and is
lost the same way, so it is downloaded into the new environment when
`guardrails-local` is carried. If that download fails, the upgrade continues
and prints the command.

If the extras themselves fail to install, the build fails and the live install
is untouched, as any other build failure is today. The message names
`ziro upgrade --without-extras`, which leaves them out.

### 5.6 Proof in CI

A job builds both wheels, installs `ziro-core` alone, asserts that the removed
modules are absent, and drives one scripted turn, one memory save and one
memory load. A unit test does the same quickly by blocking imports in a
subprocess, and imports every `ziro.*` module that way so a new top-level
import fails the build.

## 6. Testing

- Unit: the blocked-import test, one behaviour test per row of 5.3, the
  extras-carry logic, and an Intel Mac resolve with `uv pip compile`.
- Packaging: the built wheel's METADATA has the pin and `ziro-core[standard]`;
  `standard` equals the pre-F52 dependency set (a fixed list in the test).
- Existing suites keep passing: the dev environment installs `ziro`, so it has
  everything. One assertion on the old DuckDuckGo message changes.

## 7. Decisions for the owner

1. **Keep `pip install ziro` full and make only `ziro-core` lean?**
   Recommended: yes (approach A).
2. **Drop the `tui`, `lsp` and `keyring` extras from #201?** Recommended: yes.
   Together they save about 5 MB. `tui` would also mean untangling `main.py:15`
   from `tui/theme.py`, which imports Textual at module level. A host that wants
   no Textual installs `ziro-core`.
3. **Drop the front-end entry points (`ziro.tui.panels`, `ziro.commands`)?**
   Recommended: yes, until a package wants one. Plugins already add commands.
   `ziro.capabilities` gets a documentation page.
4. **`pip install -U ziro-core` becomes lean for existing embedders.**
   Recommended: accept it before 1.0, with a release note: use
   `ziro-core[standard]` for the old set.
5. **Intel Macs: install without semantic search?** Recommended: yes. The
   alternative is to state that they are unsupported.
