"""The tool-call journal: a call that ran is never run again after a crash.

The tool node runs a round's calls in one LangGraph task, so a crash in the middle of the round loses
the results of the calls that already ran, and a reopened thread re-runs the whole round. The journal
records each call in the graph store: ``started`` before it runs, its result once it returns. When the
round runs again (after a crash, or a pause inside a later call), a finished call hands back its
saved result and a call that was cut off mid-run is reported as interrupted, never re-run.

Rows live under ``("tool_journal", <workspace and thread digest>)``, keyed by the round (the index and
id of the AI message) and the call. A round's rows are deleted when the thread's next round starts,
and with the thread.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.store.base import BaseStore, SearchItem

NAMESPACE = "tool_journal"
INTERRUPTED = (
    "This call was running when ziro stopped, so it was not run again. Its effects may be partial: "
    "check the current state before retrying."
)
PROMPT_TOOLS = frozenset({"clarify:ask_user_question", "handoff:request_handoff", "mode:exit_plan_mode"})
# They run again and pick up what they had started. The calls of a script have journal rows of their own.
REATTACH_TOOLS = frozenset({"subagent:spawn_subagent", "subagent:dispatch_subagents", "code:run_code"})


class JournaledFailure(Exception):
    """A call that failed before the crash fails the same way on the re-run, without running."""


def _serde():
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    # the state-update sentinels tools return; anything else that fails the round trip is not saved
    return JsonPlusSerializer(allowed_msgpack_modules=[
        ("ziro.tasks.reducer", "ReplaceTodos"), ("ziro.graph.state", "ReplaceActiveTools")])


def thread_namespace(thread_id: str, checkpoint_ns: str = "") -> tuple[str, str]:
    """The thread's rows, apart from another project's thread of the same id (the store is per user)."""
    from ziro.core.paths import data_identity

    digest = hashlib.sha256(f"{data_identity()}\0{thread_id}\0{checkpoint_ns}".encode()).hexdigest()[:32]
    return (NAMESPACE, digest)


def _rows(store: "BaseStore", ns: tuple[str, ...]) -> "list[SearchItem]":
    """Every row under ``ns``. The limit grows instead of paging: rows of one second come in no fixed order, so a
    second page could miss one, and the call it belongs to would run again."""
    limit = 1000
    while len(rows := list(store.search(ns, limit=limit))) >= limit:
        limit *= 4
    return rows


def clear_thread(store: "BaseStore | None", thread_id: str) -> None:
    """Drop ``thread_id``'s rows. Best-effort: a row left behind is a small leak."""
    if store is None:
        return
    try:
        ns = thread_namespace(thread_id)
        for item in _rows(store, ns):
            store.delete(ns, item.key)
    except Exception as exc:  # noqa: BLE001
        logger.debug("tool journal clear skipped for {}: {}", thread_id, exc)


class CallJournal:
    """One round's journal. Every method is best-effort: a broken store only loses the protection."""

    def __init__(self, store: "BaseStore", ns: tuple[str, ...], round_key: str) -> None:
        self._store, self._ns, self._round = store, ns, round_key
        self._rows: dict[str, dict] = {}

    @classmethod
    def open(cls, store: "BaseStore | None", config: "RunnableConfig", messages: Sequence) -> "CallJournal | None":
        conf = config.get("configurable") or {}
        thread_id = conf.get("thread_id")
        if store is None or not thread_id or not messages:
            return None
        # inside a node the namespace ends with this step's task ("tools:<id>"); the graph's own is the rest
        ns_label = "|".join(str(conf.get("checkpoint_ns") or "").split("|")[:-1])
        round_key = f"{len(messages) - 1}|{getattr(messages[-1], 'id', None) or ''}"
        journal = cls(store, thread_namespace(thread_id, ns_label), round_key)
        try:
            for item in _rows(store, journal._ns):
                if item.value.get("round") == round_key:
                    journal._rows[item.key] = item.value
                else:  # an earlier round finished, or was abandoned
                    store.delete(journal._ns, item.key)
        except Exception as exc:  # noqa: BLE001
            logger.debug("tool journal unavailable: {}", exc)
            return None
        return journal

    def key(self, call_id: str, name: str) -> str:
        blob = json.dumps([self._round, call_id, name])
        return hashlib.sha256(blob.encode()).hexdigest()[:40]

    def gate_key(self, call_id: str, name: str) -> str:
        blob = json.dumps(["gate", self._round, call_id, name])
        return hashlib.sha256(blob.encode()).hexdigest()[:40]

    def entry(self, key: str) -> dict | None:
        return self._rows.get(key)

    def gate_entry(self, key: str) -> dict | None:
        return self._rows.get(key)

    def asked(self, key: str, answer: object, command: str = "") -> None:
        """``command`` names what the command rules judged when the answer was given."""
        self._put(key, {"state": "asked", "answer": answer, **({"command": command} if command else {})})

    def planned(self, key: str, args: dict, pre_context: str | None, git_check: object, command: str = "") -> None:
        if isinstance(git_check, tuple) and len(git_check) == 2:
            git_check = (str(git_check[0]), git_check[1])
        self._put(key, {"state": "planned", "args": args, "pre_context": pre_context,
                        "git_check": git_check, **({"command": command} if command else {})})

    def denied(self, key: str, message: str, kind: str = "policy") -> None:
        """``kind`` says who refused: a script ends after a few refusals by a person, also after a restart."""
        self._put(key, {"state": "denied", "message": message, "kind": kind})

    def started_at(self, key: str) -> datetime:
        """The time first given for ``key``: a script that runs again must see the same clock (F60)."""
        row = self._rows.get(key)
        if row is None:
            row = {"state": "clock", "at": datetime.now().astimezone().isoformat()}
            self._put(key, row)
        return datetime.fromisoformat(row["at"])

    def _put(self, key: str, value: dict) -> None:
        value = {"round": self._round, **value}
        try:
            self._store.put(self._ns, key, value, index=False)
            self._rows[key] = value
        except Exception as exc:  # noqa: BLE001
            logger.debug("tool journal write failed: {}", exc)

    def started(self, key: str) -> None:
        self._put(key, {"state": "started"})

    def finished(self, key: str, result: object) -> None:
        """Save the call's result. One that would not come back identical stays ``started``."""
        from langgraph.types import Command

        kind, body = "value", result
        if isinstance(result, Command):
            if result.goto or result.resume is not None or result.graph:
                return
            kind, body = "command", result.update
        try:
            serde = _serde()
            typed = serde.dumps_typed(body)
            if serde.loads_typed(typed) != body:
                return
        except Exception as exc:  # noqa: BLE001
            logger.debug("tool journal could not save a result: {}", exc)
            return
        self._put(key, {"state": "done", "kind": kind, "type": typed[0],
                        "data": base64.b64encode(typed[1]).decode()})

    def failed(self, key: str, error: str) -> None:
        self._put(key, {"state": "failed", "error": error})

    def forget(self, key: str) -> None:
        """The call paused for an answer and must run again on resume."""
        self._rows.pop(key, None)
        try:
            self._store.delete(self._ns, key)
        except Exception as exc:  # noqa: BLE001
            logger.debug("tool journal delete failed: {}", exc)


def replay(entry: Mapping) -> object:
    """The saved outcome of a finished call: its result, or its failure raised again."""
    from langgraph.types import Command

    if entry["state"] == "failed":
        raise JournaledFailure(entry["error"])
    body = _serde().loads_typed((entry["type"], base64.b64decode(entry["data"])))
    return Command(update=body) if entry["kind"] == "command" else body


async def close_round(graph: "CompiledStateGraph", config: "RunnableConfig", store: "BaseStore | None") -> int:
    """Finish the latest tool-call round so the next user turn can proceed normally."""
    from langchain_core.messages import AIMessage, ToolMessage
    from langgraph.types import Command

    from ziro.graph.tool_call import merge_update

    snapshot = await graph.aget_state(config)
    messages = list((snapshot.values or {}).get("messages", [])) if snapshot else []
    if not messages or not isinstance(messages[-1], AIMessage) or not messages[-1].tool_calls:
        return 0
    journal = CallJournal.open(store, config, messages)
    existing = {
        message.tool_call_id
        for message in messages
        if isinstance(message, ToolMessage)
    }
    closed: list[ToolMessage] = []
    changed: dict[str, object] = {}  # what finished calls did to the state, grants given inside a script included
    for call in messages[-1].tool_calls:
        call_id, name = str(call["id"]), str(call["name"])
        if call_id in existing:
            continue
        entry = journal.entry(journal.key(call_id, name)) if journal is not None else None
        if entry is None:
            content: str | list[str | dict] = "Not run: the turn ended before this call ran"
        elif entry["state"] == "started":
            content = INTERRUPTED
        elif entry["state"] == "failed":
            content = f"Error: {entry['error']}"
        else:
            result = replay(entry)
            if isinstance(result, Command):
                update = result.update if isinstance(result.update, dict) else {}
                own = [m for m in update.get("messages", []) if isinstance(m, ToolMessage) and m.tool_call_id == call_id]
                merge_update(changed, update)
                closed.extend(own or [ToolMessage(content="Done", tool_call_id=call_id)])
                continue
            content = result.content if isinstance(result, ToolMessage) else str(result)
        closed.append(ToolMessage(content=content, tool_call_id=call_id))
    if closed:
        await graph.aupdate_state(config, {**changed, "messages": closed}, as_node="tools")
    return len(closed)


async def round_calls(
    graph: "CompiledStateGraph", config: "RunnableConfig", store: "BaseStore | None",
) -> tuple[list[str], list[str]]:
    """``(finished, pending)`` of the cut-off round: finished calls by name (a ToolMessage, or a ``done``
    journal row); the others as ``name: command`` when they carry one (a shell call), control and
    invisible characters removed, so the prompt shows what continuing would still run."""
    from langchain_core.messages import AIMessage, ToolMessage

    from ziro.plugins.text import clean_text

    snapshot = await graph.aget_state(config)
    messages = list((snapshot.values or {}).get("messages", [])) if snapshot else []
    index = next((i for i in range(len(messages) - 1, -1, -1) if isinstance(messages[i], AIMessage)), None)
    if index is None:
        return [], []
    answered = {m.tool_call_id for m in messages[index + 1:] if isinstance(m, ToolMessage)}
    journal = CallJournal.open(store, config, messages[: index + 1])
    finished, pending = [], []
    for call in messages[index].tool_calls:
        entry = journal.entry(journal.key(str(call["id"]), str(call["name"]))) if journal is not None else None
        if call["id"] in answered or (entry is not None and entry["state"] == "done"):
            finished.append(str(call["name"]))
            continue
        args = call.get("args")
        command = args.get("command") if isinstance(args, Mapping) else None
        name = clean_text(call["name"], 120)
        if not isinstance(command, str) or args is None:
            pending.append(name)
            continue
        shown = clean_text(command, 301)
        where = f" (in {clean_text(args['cwd'], 120)})" if args.get("cwd") else ""
        cut = "… (cut, it is longer)" if len(shown) > 300 or len(command) > 2000 else ""
        pending.append(f"{name}{where}: {shown[:300]}{cut}")
    return finished, pending


async def finished_calls(graph: "CompiledStateGraph", config: "RunnableConfig", store: "BaseStore | None") -> list[str]:
    """Names of the cut-off round's calls that already finished (a ToolMessage, or a ``done`` journal row)."""
    return (await round_calls(graph, config, store))[0]
