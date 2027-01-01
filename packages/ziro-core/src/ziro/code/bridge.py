"""The functions a script calls, and the only way from a script to ziro's tools (F60).

Every call takes the two steps of a direct one, ``judge`` and ``execute``. Added here is what a direct round has
from the model and the tool node: a stable id per call, an order, limits, and a result that is safe to give to
code. Code may catch any exception, so what must end a script is kept in ``stop_error`` and every later call
is refused.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command
from loguru import logger

from ziro.code.config import DIRECT_ONLY
from ziro.code.runtime import MAX_TOTAL_VALUES, ToolFn, ToolResult, count_values
from ziro.code.stubs import HEADER, argument_names, function_names, stub_for
from ziro.graph.nodes import _tool_content_text
from ziro.graph.tool_call import CallOutcome, CallRequest, Refused, RoundContext, ScriptApproval, execute, judge, shown_code
from ziro.io.media import is_media_block
from ziro.permissions.gate import redact_args
from ziro.subagents.leases import LeaseLost

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

MAX_RESULT_BYTES = 1_000_000  # one result
MAX_DATA_BYTES = 100_000  # a longer one is not parsed, code can do that itself
MAX_TOTAL_RESULT_BYTES = 16_000_000  # all results of one script
MAX_ARGUMENT_CHARS = 1_000_000  # one call
MAX_DENIALS = 3
MAX_PARALLEL_READS = 8
MAX_CALLS_CEILING = 200
_MAX_DEPTH = 100
_MAX_SHOWN_COMMAND = 10_000
_KEPT_ARGS, _KEPT_TEXT = 2_000, 200  # characters per call, in the thread and in the events

# Ziro's own tools here only read. Everything else runs one at a time, in the order code called it.
PARALLEL_NAMESPACES = frozenset({"fs", "rag", "webfetch", "websearch", "lsp", "system"})

_MEDIA_TYPES = frozenset({"image", "image_url", "audio", "video", "file", "document"})
_MEDIA_NOTE = "[images and files are not passed to code]"
_ESCAPE = re.compile(r"""\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(["'\\/bfnrt]))""")
_ESCAPED = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class ScriptStopped(RuntimeError):
    """The script may call nothing more."""


@dataclass(frozen=True)
class CallRecord:
    """One call as the message to the model and the loop guards read it. Secrets are out."""

    name: str
    args: str  # a shell call's whole command
    ok: bool
    reason: str  # why it is not ok
    result: str  # a shell call's exit line and the line that names the failure

    def kept(self) -> dict[str, object]:
        """The call as the thread and the front-ends get it. The full reason is in the message."""
        return {**asdict(self), "args": self.args[:_KEPT_ARGS], "reason": self.reason[:_KEPT_TEXT]}


@dataclass(frozen=True)
class _Offered:
    name: str  # what a direct call would use
    qname: str
    tool: BaseTool
    arguments: dict[str, str] | None  # as code writes them -> as the tool wants them; None: any name


def nested_call_id(parent: str, qname: str, args: Mapping[str, object], occurrence: int) -> str:
    """The same for the same call of a script that runs again, whatever order its calls finish in: the journal and
    the approvals are keyed on it."""
    blob = json.dumps([parent, qname, args, occurrence], sort_keys=True)
    return f"code_{hashlib.sha256(blob.encode()).hexdigest()[:40]}"


def _event_writer() -> Callable[[dict[str, object]], None]:
    """LangGraph's ``custom`` stream, which reaches the front-end as every other event does. Nothing is written to
    stdout, and a turn that nobody streams drops the events."""
    from langgraph.config import get_stream_writer

    try:
        return get_stream_writer()
    except (RuntimeError, KeyError):  # not in a graph
        return lambda _event: None


def _plain(value: object, text: Callable[[str], str], depth: int = 0) -> object:
    """A copy of ``value`` with ``text`` applied to every string and key. ``ValueError`` for what JSON cannot say."""
    if type(value) is str:
        return text(value)
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if depth >= _MAX_DEPTH:
        raise ValueError("is nested too deeply")
    if type(value) is list:
        return [_plain(item, text, depth + 1) for item in value]
    if type(value) is dict and all(type(key) is str for key in value):
        return {text(key): _plain(item, text, depth + 1) for key, item in value.items()}
    raise ValueError(f"holds a {type(value).__name__} that JSON does not have")


def _valid_unicode(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8")  # half a surrogate pair would end the script


def _unescape(text: str) -> str:
    def char(found: re.Match[str]) -> str:
        code, short = found[1] or found[2], found[3]
        return chr(int(code, 16)) if code else _ESCAPED.get(short, short)

    return _ESCAPE.sub(char, text).encode("utf-16", "surrogatepass").decode("utf-16", "replace")  # joins the pairs


def _without_media(outcome: CallOutcome) -> tuple[str, bool]:
    """The outcome's text, and whether something in it was no text. An MCP image is a block with its bytes in it."""
    result = outcome.result
    content = result.content if isinstance(result, ToolMessage) else result
    if outcome.failed or isinstance(result, Command) or not isinstance(content, list):
        return outcome.text, is_media_block(outcome.artifact)
    kept = [b for b in content if not (isinstance(b, dict) and (b.get("type") in _MEDIA_TYPES or is_media_block(b)))]
    media = len(kept) < len(content)
    return (_tool_content_text(kept) if kept else "") if media else outcome.text, media or is_media_block(outcome.artifact)


def _shell_summary(text: str) -> str:
    """The exit line, and the line in which the loop guards find the failure: they read it like the whole output."""
    from ziro.hooks.guards import _FAILURE_SIGNATURE_PATTERNS

    first = text.split("\n", 1)[0]
    for pattern in _FAILURE_SIGNATURE_PATTERNS:
        if found := pattern.search(text):
            end = text.find("\n", found.end())
            shown = text[text.rfind("\n", 0, found.start()) + 1:end if end >= 0 else None]
            return first[:200] if shown == first else f"{first[:90]}\n{shown[:200]}"
    return first[:200]


class CodeBridge:
    """One script's calls. ``close`` it however the script ends.

    ``ctx`` is the live context of the round that runs the script: grants given in it count, and the calls share
    its journal and limits. What the calls change in the thread's state is in ``state_update``, for the
    ``Command`` that ``run_code`` returns, so that it is saved together with the result."""

    def __init__(self, ctx: RoundContext, parent_call_id: str, *, max_calls: int,
                 approvals: Literal["call", "script"], code: str, names: Mapping[str, str] | None = None) -> None:
        """``names`` are the function names the model was told, by the name each tool is offered under."""
        if not ctx.queue_path:
            raise ValueError("calls from code need the approval queue: a script cannot be paused and played back")
        self.max_calls = min(max_calls, MAX_CALLS_CEILING)
        self.stop_error: BaseException | None = None
        self.not_run = 0  # refused before they had a number: past the limit, or after the script was stopped
        self._outer, self._parent, self._code = ctx, parent_call_id, code

        offered: dict[str, _Offered] = {}
        secrets: dict[str, None] = {}
        for name, tool in ctx.tool_map.items():
            qname = ctx.qualified_name_map.get(name) or ctx.registry.resolve_qualified_name(name) or name
            if qname in DIRECT_ONLY or any(o.qname == qname for o in offered.values()):
                continue  # one tool may have several names
            arguments: dict[str, str] | None = None
            try:
                arguments = argument_names(tool)
            except Exception as exc:  # noqa: BLE001 - as in stub_for: the tool still checks its own arguments
                logger.debug("no argument names for '{}': {}", qname, type(exc).__name__)
            offered[name] = _Offered(name, qname, tool, arguments)
            secrets.update(dict.fromkeys(map(str, (tool.metadata or {}).get("granted_secrets") or ())))
        told = {name: names[name] for name in offered if name in names} if names else {}
        names = dict(sorted({**told, **function_names(offered.keys() - told.keys(), told.values())}.items()))
        self.functions: dict[str, ToolFn] = {py: self._function(offered[name]) for name, py in names.items()}
        self.stubs = HEADER + "\n".join(stub_for(py, offered[name].tool) for name, py in names.items()) + "\n"

        script = None
        if approvals == "script":
            journal = ctx.journal
            script = ScriptApproval(
                key=journal.gate_key(parent_call_id, "script approval") if journal is not None else "",
                token=hashlib.sha256(code.encode("utf-8", "surrogatepass")).hexdigest(), code="", secrets=", ".join(secrets))
            row = journal.gate_entry(script.key) if journal is not None else None
            if row is not None and row["state"] == "asked" and row.get("command") == script.token:
                allowed = row["answer"]["action"] in ("allow", "allow_always", "allow_session")
                script.answer = "allow" if allowed else "deny"
        granted = ctx.state_update.get("tool_permissions")
        # ran_any: every approval that showed the state of something is checked again right before its call runs,
        # so no order of parallel calls can get around that
        self._ctx = replace(ctx, state_update={"tool_permissions": list(granted)} if granted else {},
                            ran_any=True, script=script, code_calls=lambda: self.records)

        self._write = _event_writer()
        self._closed = False
        self._started = 0
        self._denials = 0
        self._tasks: set[asyncio.Task[object]] = set()
        self._seen: dict[str, int] = {}  # how often each same call was made
        self._judging, self._writing = asyncio.Lock(), asyncio.Lock()
        self._reading = asyncio.Semaphore(MAX_PARALLEL_READS)
        self._bytes_left, self._values_left = MAX_TOTAL_RESULT_BYTES, MAX_TOTAL_VALUES
        # by call number, so the lists are in the order code made the calls
        self._records: dict[int, CallRecord] = {}
        self._extras: dict[int, str] = {}
        self._artifacts: dict[int, object] = {}

    @property
    def records(self) -> list[CallRecord]:
        return [self._records[i] for i in sorted(self._records)]

    @property
    def extras(self) -> list[str]:
        """What hooks and the language server attached to calls: for the model, not for code."""
        return [self._extras[i] for i in sorted(self._extras)]

    @property
    def artifacts(self) -> list[object]:
        """Media the calls returned: for the model, not for code."""
        return [self._artifacts[i] for i in sorted(self._artifacts)]

    @property
    def state_update(self) -> dict[str, object]:
        return self._ctx.state_update

    async def clock(self) -> tuple[datetime, int]:
        """The time and the random seed of this script, the same when it runs again after a crash: a call whose
        arguments come from them must keep its id."""
        journal = self._ctx.journal
        if journal is None:
            started = datetime.now().astimezone()
        else:
            started = await asyncio.to_thread(journal.started_at, journal.gate_key(self._parent, "script start"))
        digest = hashlib.sha256(f"{self._parent}\0{started.isoformat()}".encode()).digest()
        return started, int.from_bytes(digest[:6], "big")

    def show(self, kind: Literal["code_start", "code_call_start", "code_call_end"], **data: object) -> None:
        """Tell the front-end, at once. ``data`` must have no secrets in it."""
        try:
            self._write({"type": kind, "parent_call_id": self._parent, **data})
        except Exception as exc:  # noqa: BLE001 - a call must not fail because it could not be shown
            logger.debug("a script's event was not shown: {}", type(exc).__name__)

    def _keep(self, index: int, record: CallRecord) -> None:
        self._records[index] = record
        self.show("code_call_end", index=index, **record.kept())

    async def close(self) -> None:
        """End every call that still runs or waits, and refuse new ones. Safe to call twice."""
        self._closed = True
        running = [t for t in self._tasks if t is not asyncio.current_task()]
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)

    # --- one call ------------------------------------------------------------------------------------------

    def _function(self, offered: _Offered) -> ToolFn:
        async def call(*args: object, **kwargs: object) -> ToolResult:
            # Nothing is awaited before the call has its number: that is what keeps parallel calls under the limit.
            if self._closed:
                raise asyncio.CancelledError
            if self.stop_error is not None:
                self.not_run += 1
                raise self._stopped()
            if self._started >= self.max_calls:
                self.not_run += 1
                return _refusal(f"Not run: a script may make at most {self.max_calls} calls.")
            index = self._started
            self._started += 1
            self.show("code_call_start", index=index, name=offered.qname)  # no arguments: to redact them takes a wait
            task = asyncio.current_task()
            if task is not None:
                self._tasks.add(task)
            try:
                return await self._numbered(index, offered, args, kwargs)
            finally:
                if task is not None:
                    self._tasks.discard(task)
        return call

    async def _numbered(self, index: int, offered: _Offered, positional: tuple[object, ...],
                        given: dict[str, object]) -> ToolResult:
        try:
            args, blob = self._arguments(offered, positional, given)
        except ValueError as exc:
            reason, shown = await asyncio.to_thread(lambda: (self.hide(str(exc)), self.hide(", ".join(given))))
            self._keep(index, CallRecord(offered.qname, shown[:200], False, reason, ""))
            return _refusal(reason)
        same = f"{offered.qname}\0{blob}"
        occurrence = self._seen.get(same, 0)
        self._seen[same] = occurrence + 1
        call_id = nested_call_id(self._parent, offered.qname, args, occurrence)

        outcome: CallOutcome | None = None
        executing = False
        ran = args
        try:
            async with self._judging:  # one at a time: the first answer may settle the next question
                self._go_on()
                if (script := self._ctx.script) is not None and not script.code:
                    script.code = await asyncio.to_thread(shown_code, self._code, self._ctx.redactor)
                verdict = await judge(self._ctx, CallRequest(offered.name, args, call_id, "code"))
                await self._after_judge(verdict)
                ended = self.stop_error is not None  # by this call, not by one that is judged while it is recorded
            if isinstance(verdict, Refused):
                refused = await asyncio.to_thread(self.hide, verdict.message)
                await self._record(index, offered, args, False, refused)
                if ended:
                    raise self._stopped()
                return _refusal(refused)
            ran = verdict.args
            reads = verdict.source == "local" and verdict.qname.rsplit(":", 1)[0] in PARALLEL_NAMESPACES
            async with self._reading if reads else self._writing:
                self._go_on()
                executing = True
                outcome = await execute(self._ctx, verdict)
            return await self._result(index, offered, ran, outcome)
        except ScriptStopped as exc:
            if index not in self._records:
                await self._record(index, offered, ran, False, f"Not run: {exc}")
            raise
        except (asyncio.CancelledError, LeaseLost, GraphBubbleUp) as exc:
            task = asyncio.current_task()
            if not isinstance(exc, asyncio.CancelledError) or not (task is not None and task.cancelling()):
                self.stop_error = self.stop_error or exc  # not our own close(): a question withdrawn, a lease lost
            if outcome is not None and outcome.ok:
                await self._record(index, offered, ran, True, "")
            else:
                await self._record(index, offered, ran, False, "Stopped while it ran: its effects may be partial."
                                   if executing else "Not run: the script ended first.")
            raise
        except Exception as exc:  # noqa: BLE001 - a check that fails must not let the call through, nor end the turn
            text = f"Error: {await self._ctx.error_text(exc)}"
            logger.warning("a call of '{}' from code failed: {}", offered.qname, text)
            text = await asyncio.to_thread(self.hide, text)
            await self._record(index, offered, ran, False, text)
            return _refusal(text)

    def _stopped(self) -> ScriptStopped:
        return ScriptStopped(str(self.stop_error) if isinstance(self.stop_error, ScriptStopped) else "the script was ended")

    def _go_on(self) -> None:
        """Asked again after every wait: the script may have ended meanwhile."""
        if self._closed:
            raise asyncio.CancelledError
        if self.stop_error is not None:
            raise self._stopped()

    def _arguments(self, offered: _Offered, positional: tuple[object, ...], given: dict[str, object]) -> tuple[dict[str, object], str]:
        """The arguments under the tool's own names, as a copy code cannot change, and as canonical JSON."""
        if positional:
            raise ValueError("Pass every argument by name.")
        names = offered.arguments
        # `**{...}` gets past the type check, and some of a tool's parameters are ziro's to fill
        if names is not None and (unknown := [name for name in given if name not in names]):
            raise ValueError(f"No such argument: {', '.join(unknown)[:200]}. It takes: {', '.join(names) or 'none'}.")
        left = MAX_ARGUMENT_CHARS

        def counted(text: str) -> str:
            nonlocal left
            left -= len(text)
            if left < 0:
                raise ValueError("is too large")
            return _valid_unicode(text)

        try:
            if count_values(given, MAX_TOTAL_VALUES) > MAX_TOTAL_VALUES:  # first: small values can be endless as text
                raise ValueError("is too large")
            args = {name if names is None else names[name]: _plain(value, counted) for name, value in given.items()}
            return args, json.dumps(args, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"An argument {exc}. Use only dict, list, str, int, float, bool and None.") from None

    async def _after_judge(self, verdict: object) -> None:
        ctx, outer = self._ctx, self._outer
        outer.durable_grants = ctx.durable_grants  # judge may have read them anew
        if ctx.new_session and ctx.store is not None:
            from ziro.permissions.store import save_session_grant, session_of

            # The node saves these after the round, and a crash before that would lose what the person said.
            session = session_of(ctx.config.get("configurable") or {})
            for key, given_by in list(ctx.new_session.items()) if session else []:
                try:
                    await asyncio.to_thread(save_session_grant, ctx.store, session, key, given_by)
                except Exception as exc:  # noqa: BLE001 - the node tries again
                    logger.debug("session grant not saved yet: {}", type(exc).__name__)
        if isinstance(verdict, Refused) and verdict.kind == "human":
            self._denials += 1
            if ctx.script is not None and ctx.script.answer == "deny":
                self.stop_error = self.stop_error or ScriptStopped("the script was ended: it was not approved")
            elif self._denials >= MAX_DENIALS:
                self.stop_error = self.stop_error or ScriptStopped(f"the script was ended: {MAX_DENIALS} of its calls were not approved")

    # --- what code and the model get to see ----------------------------------------------------------------

    def hide(self, text: str) -> str:
        """``text`` without secrets, also where JSON wrote one with escapes. Blocking: the redactor may read files.

        When only the unescaped text shows a secret, that is the text given back: correct JSON matters less."""
        text = _valid_unicode(text)
        redactor = self._ctx.redactor
        if redactor is None:
            return text
        text = plain = redactor(text)
        for _ in range(3):  # JSON inside JSON is escaped twice
            if "\\" not in plain:
                break
            plain = _unescape(plain)
            if (safe := redactor(plain)) != plain:
                return safe
        return text

    def _parsed(self, text: str) -> tuple[str, object]:
        """``text`` without secrets, and what it says when it is JSON."""
        safe = self.hide(text)
        if len(text) > MAX_DATA_BYTES or len(text.encode("utf-8", "replace")) > MAX_DATA_BYTES:
            return safe, None
        try:
            raw = json.loads(text)
            data = _plain(raw, self.hide)
            if data == raw:
                return safe, data if safe == _valid_unicode(text) else None
            written = json.dumps(data, ensure_ascii=False)
        except (ValueError, RecursionError):
            return safe, None
        # a secret made of digits is a number here, which only the whole text shows
        return (written, data) if self.hide(written) == written else (safe, None)

    async def _result(self, index: int, offered: _Offered, args: dict[str, object], outcome: CallOutcome) -> ToolResult:
        text, media = _without_media(outcome)
        if media and outcome.artifact is not None:
            self._artifacts[index] = outcome.artifact

        def prepare() -> tuple[str, object, str]:
            safe, data = (self.hide(text), None) if media or outcome.failed else self._parsed(text)
            return safe, data, self.hide(outcome.extra)

        text, data, extra = await asyncio.to_thread(prepare)
        if extra:
            self._extras[index] = extra
        await self._record(index, offered, args, outcome.ok, text)
        # from here on nothing is awaited: parallel results share what is left
        whole = text.encode("utf-8")
        room = min(MAX_RESULT_BYTES, self._bytes_left)
        self._bytes_left -= min(len(whole), room)
        if len(whole) > room:
            text = f"{whole[:room].decode('utf-8', 'ignore')}\n[result cut: {room:,} of {len(whole):,} bytes]"
            data = None
        if data is not None:
            values = count_values(data, self._values_left)
            if values > self._values_left:
                data = None
            else:
                self._values_left -= values
        if media:
            text = f"{text}\n{_MEDIA_NOTE}".lstrip()
        return {"ok": outcome.ok, "text": text, "data": data}

    async def _record(self, index: int, offered: _Offered, args: dict[str, object], ok: bool, text: str) -> None:
        """``text`` is the result, or why there is none, with secrets already out."""
        shell = offered.qname == "shell:run_shell"

        def shown() -> str:
            if shell:
                return self.hide(str(args.get("command", "")))[:_MAX_SHOWN_COMMAND]
            try:
                safe = _plain(args, self.hide)  # before redact_args cuts: half a secret is not found
            except ValueError:  # a hook may have put anything there
                return "(not shown)"
            return json.dumps(redact_args(safe) if isinstance(safe, dict) else {}, ensure_ascii=False)[:200]

        summary = _shell_summary(text) if shell else text[:200]
        reason = "" if ok else summary if shell and text.startswith("exit_code=") else text[:4_000]
        self._keep(index, CallRecord(offered.qname, await asyncio.to_thread(shown), ok, reason, summary))


def _refusal(text: str) -> ToolResult:
    return {"ok": False, "text": text, "data": None}
