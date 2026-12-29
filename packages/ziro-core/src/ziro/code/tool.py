"""``run_code``: the model writes Python, and its functions are the other tools (F60).

``CodeTools`` is one graph's: the tool, and the function names and signatures the model is told. The names come
from everything that can be loaded, not from what is, so loading a tool never renames another's function."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING, Annotated

from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from langgraph.types import Command

from ziro.code.bridge import CallRecord, CodeBridge, ScriptStopped
from ziro.code.config import CODE_CALLS, DIRECT_ONLY, RUN_CODE, CodeConfig, turn_mode
from ziro.code.runtime import CodeOutcome
from ziro.code.stubs import function_names, stub_for
from ziro.graph.nodes import _HOOK_DATA_FLOOR_TOKENS, _cap_tool_text, core_qualified_names, offered_names
from ziro.graph.tool_call import CURRENT_ROUND
from ziro.io.media import is_media_block

if TYPE_CHECKING:
    from ziro.tools.registry import ToolRegistry

MAX_LISTED = 20  # calls that went well, one line each; every other call is listed
MAX_MEDIA = 10  # images and files one script hands to the model
_MIN_REASON, _MAX_REASON = 80, 4_000  # characters of why one call failed
_MIN_BODY = 400  # of the value and the printed text, however much the calls take
_KEPT_ARGS, _KEPT_TEXT = 2_000, 200  # per call, in the thread

_WHEN = {
    "mixed": "Use it when a task needs several tool calls whose results you can filter, count or combine in code: "
             "loops over files, many reads or fetches at once. Use a direct call for a single step, or when you must "
             "read a result yourself before you can choose the next step.",
    "only": "Every tool that is not in your tool list is called from here, also for a single step. Put calls that do "
            "not need your judgement in between into one script; end the script where you must read a result yourself "
            "before you can choose the next step.",
}
_DESCRIPTION = '''Run a Python script that calls your tools. {when}

How it works
- Every function below is async and takes keyword arguments only: `await read_file(path="a.py")`. Run calls together with `await asyncio.gather(*[...])`.
- Every call returns `{{"ok": bool, "text": str, "data": ...}}`. A failed or refused call does not raise: check `r["ok"]`, the reason is in `r["text"]`. `data` is the parsed value when the result is JSON of moderate size, else `None`.
- The value of the last expression is the result you get back, so end the script with one. Return only what you need. `print` works too, up to 100 KB.
- The script is checked before it runs. A wrong function name, argument or result key is an error, and nothing has run.
- Limits: {max_calls} tool calls, 10 seconds of computing (waiting for tools is free), 128 MB. Nothing is kept between scripts.
- The script itself has no files, network, environment or processes. `open`, `os.environ` and `subprocess` fail; use the functions.
- The clock stands still at the start of the script.

Python that does not work here
- `yield`, `del`, `async with`, `async for`, `except*`, `return` outside a function, inheriting from built-in classes (also your own exceptions), `super`, `@property`, `@staticmethod`, `@classmethod`.
- A method as a value: write `key=lambda s: s.lower()`, not `key=str.lower`; `key=lambda k: d[k]`, not `key=d.get`.
- `map`, `filter`, `getattr`, `hasattr`, `setattr`, `dir`, `vars`, `globals`, `format()`: use comprehensions and f-strings.
- From asyncio only `gather` (without `return_exceptions`), `sleep` and `run`. No `create_task`, `wait_for`, `Semaphore`, `TaskGroup`.
- `re.sub` with a function, `str.translate`, `OrderedDict`, `TypedDict`.
- Modules you can import: asyncio, base64, bisect, collections, copy, csv, dataclasses, datetime, decimal, fnmatch, functools, hashlib, itertools, json, math, pathlib (names only), random, re, statistics, time, tomllib, typing, unicodedata. No others.

Example
```python
import asyncio

found = await grep(pattern="TODO", path="src", output_mode="files")
files = [] if found["text"].startswith("[no matches") else found["text"].splitlines()
reads = await asyncio.gather(*[read_file(path=f) for f in files])
{{f: r["text"].count("TODO") if r["ok"] else r["text"] for f, r in zip(files, reads)}}
```

Functions (load_tools adds more: its reply shows their signatures)
```python
{stubs}
```'''


class CodeTools:
    def __init__(self, config: CodeConfig, registry: ToolRegistry, core_tools: list[BaseTool],
                 max_tokens: int | None) -> None:
        self.mode = config.mode
        self._config, self._registry, self._max_tokens = config, registry, max_tokens
        self._core_tools = core_tools
        self._core_qnames = core_qualified_names(registry, core_tools)
        core = {t.name: t for t in core_tools if self._core_qnames.get(t.name, t.name) not in DIRECT_ONLY}
        self._core_functions = function_names(core)
        stubs = "\n".join(stub_for(py, core[name]) for name, py in self._core_functions.items())
        self.tool = self._make_tool(_DESCRIPTION.format(
            when=_WHEN["only" if self.mode == "only" else "mixed"], max_calls=config.max_calls, stubs=stubs))
        self.meta_tools: list[BaseTool] = [self.tool]  # the graph sets the whole list

    def _loadable(self) -> dict[str, str]:
        """Qualified name -> the name a loadable tool is offered under, for those code may call."""
        offered = offered_names(self._registry, self._core_tools, self.meta_tools, self._core_qnames)
        return {q: name for q, name in offered.items() if q not in DIRECT_ONLY}

    def function_names(self) -> dict[str, str]:
        """The name each tool is offered under -> its function. A core tool's never changes: it is in the
        description."""
        core = self._core_functions
        loadable = [name for name in self._loadable().values() if name not in core]
        return {**core, **function_names(loadable, core.values())}

    def function_of(self, qname: str) -> str:
        offered = {**{q: name for name, q in self._core_qnames.items()}, **self._loadable()}.get(qname, qname)
        return self.function_names().get(offered, offered)

    def signatures(self, qnames: Iterable[str]) -> list[str]:
        """One line for each of these loaded tools that code may call and the description does not have."""
        offered = self._loadable()
        wanted = [q for q in dict.fromkeys(qnames) if q in offered]
        if not wanted:
            return []
        names = self.function_names()
        return [stub_for(names[offered[q]], made) for q in wanted for made in self._registry.get([q])]

    def load_reply(self, qnames: list[str]) -> str:
        """What ``load_tools`` adds to its answer."""
        ctx = CURRENT_ROUND.get()
        if ctx is None or turn_mode(self.mode, ctx.config.get("configurable") or {}) == "off":
            return ""
        lines = self.signatures(qnames)
        how = "Call them from run_code" if self.mode == "only" else "From run_code, call them as"
        return f"\n{how}:\n" + "\n".join(lines) if lines else ""

    def lost_signatures(self, active: list[str], messages: Sequence[BaseMessage]) -> str:
        """A note with the signatures of loaded tools that are in no message any more: compaction took them."""
        lines = self.signatures(active)
        if not lines:
            return ""
        replies = [m.content for m in messages if isinstance(m, ToolMessage) and isinstance(m.content, str)
                   and "async def " in m.content]
        lost = [line for line in lines if not any(line in reply for reply in replies)]
        return "Loaded tools you can call from run_code:\n" + "\n".join(lost) if lost else ""

    def _make_tool(self, description: str) -> BaseTool:
        async def run_code(code: str, tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:
            from ziro.code.runtime import run_script

            ctx = CURRENT_ROUND.get()
            assert ctx is not None, "run_code runs in the tool node only"
            bridge = CodeBridge(ctx, tool_call_id, max_calls=self._config.max_calls, approvals=self._config.approvals,
                                code=code, names=self.function_names())
            try:
                started_at, seed = await bridge.clock()
                outcome = await run_script(code, bridge.functions, bridge.stubs, started_at=started_at, seed=seed)
            finally:
                await bridge.close()
            if bridge.stop_error is not None and not isinstance(bridge.stop_error, ScriptStopped):
                raise bridge.stop_error  # what code may have caught ends this call as it ends a direct one
            text = await asyncio.to_thread(result_text, outcome, bridge, self._max_tokens)
            media = [a for a in bridge.artifacts if is_media_block(a)][:MAX_MEDIA]
            return Command(update={**bridge.state_update, "messages": [ToolMessage(
                text, tool_call_id=tool_call_id, status="error" if outcome.error is not None else "success",
                additional_kwargs={CODE_CALLS: call_records(bridge.records)}, artifact=media or None)]})

        run_code.__doc__ = description  # so the arguments' schema has it too: the compaction estimate counts that
        return StructuredTool.from_function(coroutine=run_code, name=RUN_CODE, description=description)


def call_records(records: Iterable[CallRecord]) -> list[dict[str, object]]:
    """The calls as the thread keeps them. The full reasons are in the message."""
    return [{**asdict(r), "args": r.args[:_KEPT_ARGS], "reason": r.reason[:_KEPT_TEXT]} for r in records]


def _written(value: object) -> str:
    if value is None or isinstance(value, str):
        return value or ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):  # a date, a set, a key that is no text
        return str(value)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _calls_text(records: list[CallRecord], not_run: int, max_chars: int | None) -> str:
    """Every call that did not work, with its reason, and the first that did. This part is never cut: a script may
    have swallowed a failure."""
    failed = sum(not r.ok for r in records)
    good = len(records) - failed
    lines = [f"Calls: {len(records)}, {failed} of them failed" if failed else f"Calls: {len(records)}"] if records else []
    each = _MAX_REASON if max_chars is None or not failed else max(_MIN_REASON, min(_MAX_REASON, max_chars // 2 // failed))
    listed = 0
    for r in records:
        if r.ok and (listed := listed + 1) > MAX_LISTED:
            continue
        args = _one_line(r.args)[:120]
        lines.append(f"- {r.name} {args}: " + ("ok" if r.ok else f"failed: {_one_line(r.reason)[:each]}"))
    if good > MAX_LISTED:
        lines.append(f"{good - MAX_LISTED} more calls went well.")
    if not_run:
        lines.append(f"{not_run} more calls were not run: the script was at its limit, or had been ended.")
    return "\n".join(lines)


def result_text(outcome: CodeOutcome, bridge: CodeBridge, max_tokens: int | None) -> str:
    """What the model reads: the value, the printed text, the calls, and what hooks and the language server said.
    No secret is in it. Blocking: the redactor may read files."""
    max_chars = max_tokens * 4 if max_tokens and max_tokens > 0 else None
    calls = _calls_text(bridge.records, bridge.not_run, max_chars)
    left_out = len([a for a in bridge.artifacts if is_media_block(a)]) - MAX_MEDIA
    if left_out > 0:
        calls += f"\n{left_out} more images or files were read than one script can show you."
    error = f"The script failed: {bridge.hide(outcome.error)}" if outcome.error is not None else ""
    if isinstance(bridge.stop_error, ScriptStopped):
        error += f"\nIt was stopped: {bridge.stop_error}." if error else f"The script was stopped: {bridge.stop_error}."

    value, printed = bridge.hide(_written(outcome.value)), bridge.hide(outcome.printed).rstrip()
    if not (value or printed or error):
        value = "(the script ended with no value)"
    body = value + (f"\n\nPrinted:\n{printed}" if printed else "")
    if max_chars is not None:
        room = max(_MIN_BODY, max_chars - len(calls) - len(error))
        if value and printed and len(body) > room:  # neither pushes the other out
            half = room // 2
            keep = max(half, room - len(printed)) if len(value) > half else len(value)
            body = f"{_cap_tool_text(value, keep // 4)}\n\nPrinted:\n{_cap_tool_text(printed, max(1, (room - min(keep, len(value))) // 4))}"
        else:
            body = _cap_tool_text(body, room // 4)
    parts = [error, body, calls]
    text = "\n\n".join(p for p in parts if p)
    if extras := "\n\n".join(bridge.extras):
        room_tokens = None if max_tokens is None or max_chars is None else max(_HOOK_DATA_FLOOR_TOKENS, max_tokens - len(text) // 4)
        text += f"\n\n{_cap_tool_text(extras, room_tokens)}"
    return text

