"""Dump a probe thread's tool-call trace from a fixture repo's checkpointer.

    DB=<fixture>/.ziro/data/checkpoints.db <ziro-python> trace.py probe-<name>

Run with the interpreter of the ziro install under test (it has langgraph).
"""

import json
import os
import sqlite3
import sys

from langgraph.checkpoint.sqlite import SqliteSaver

saver = SqliteSaver(sqlite3.connect(os.environ["DB"], check_same_thread=False))
tup = saver.get_tuple({"configurable": {"thread_id": sys.argv[1]}})
msgs = tup.checkpoint["channel_values"].get("messages", []) if tup else []
calls = rounds = 0
for m in msgs:
    if m.type == "ai" and m.tool_calls:
        rounds += 1
        for tc in m.tool_calls:
            calls += 1
            print(f"CALL {tc['name']} {json.dumps(tc['args'])[:220]}")
    elif m.type == "tool":
        c = m.content if isinstance(m.content, str) else str(m.content)
        print(f"  -> {c[:260]!r}")
print(f"TOOL_CALLS={calls} TOOL_ROUNDS={rounds} MESSAGES={len(msgs)}")
