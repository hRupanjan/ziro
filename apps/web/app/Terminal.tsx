"use client";

import { useEffect, useRef, useState } from "react";
import "./terminal.css";

/** One rendered transcript line. `hold` is how long to wait after showing it. */
type Line = {
  kind: "user" | "think" | "tool" | "out" | "answer" | "blank";
  text: string;
  hold: number;
  /** Side-pane state after this line lands. */
  todos?: [string, "done" | "active" | "todo"][];
  tools?: string[];
  pct?: number;
};

// A real turn, in the order the TUI actually streams one: reasoning collapses to
// a summary, tool calls render inline with a result preview, then the answer.
const SCRIPT: Line[] = [
  {
    kind: "user",
    text: "why is the retry backoff firing twice per failure?",
    hold: 700,
    todos: [
      ["read the retry path", "active"],
      ["find the double call", "todo"],
      ["confirm the fix", "todo"],
    ],
    pct: 12,
  },
  { kind: "think", text: "⏿ thought for 4s", hold: 520, pct: 19 },
  {
    kind: "tool",
    text: "grep(pattern: \"backoff\", path: \"packages/ziro-core/src/ziro/llm\")",
    hold: 340,
    tools: ["fs:grep"],
    pct: 27,
  },
  { kind: "out", text: "3 matches in adapter.py, registry.py", hold: 620, pct: 33 },
  {
    kind: "tool",
    text: "read_file(path: \"packages/ziro-core/src/ziro/llm/adapter.py\")",
    hold: 340,
    tools: ["fs:grep", "fs:read_file"],
    todos: [
      ["read the retry path", "done"],
      ["find the double call", "active"],
      ["confirm the fix", "todo"],
    ],
    pct: 44,
  },
  { kind: "out", text: "62 lines", hold: 700, pct: 51 },
  { kind: "blank", text: "", hold: 120 },
  {
    kind: "answer",
    text: "The wrapper retries, and the SDK client retries too.",
    hold: 380,
    pct: 58,
  },
  {
    kind: "answer",
    text: "adapter.py:214 sets max_retries on the client, then",
    hold: 340,
    pct: 62,
  },
  {
    kind: "answer",
    text: "_with_backoff wraps the same call. Set one to 0.",
    hold: 2600,
    todos: [
      ["read the retry path", "done"],
      ["find the double call", "done"],
      ["confirm the fix", "active"],
    ],
    pct: 68,
  },
];

const CLASS: Record<Line["kind"], string> = {
  user: "t-user",
  think: "t-think",
  tool: "t-tool",
  out: "t-out",
  answer: "t-answer",
  blank: "t-blank",
};

export default function Terminal() {
  const [shown, setShown] = useState(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => {
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced) {
      setShown(SCRIPT.length);
      return;
    }

    const step = (i: number) => {
      setShown(i + 1);
      // Loop back to the start so a visitor arriving late still sees the turn.
      const next = i + 1 < SCRIPT.length ? i + 1 : 0;
      timer.current = setTimeout(
        () => (next === 0 ? setShown(0) : undefined, step(next)),
        SCRIPT[i].hold,
      );
    };

    timer.current = setTimeout(() => step(0), 600);
    return () => clearTimeout(timer.current);
  }, []);

  const visible = SCRIPT.slice(0, shown);
  const last = [...visible].reverse();
  const todos = last.find((l) => l.todos)?.todos ?? [
    ["read the retry path", "todo"],
    ["find the double call", "todo"],
    ["confirm the fix", "todo"],
  ];
  const tools = last.find((l) => l.tools)?.tools ?? [];
  const pct = last.find((l) => l.pct !== undefined)?.pct ?? 8;
  const streaming = shown > 0 && shown < SCRIPT.length;

  return (
    <div className="term" role="img" aria-label="The Ziro terminal interface debugging a retry loop: a tool call, a file read, then the answer.">
      <div className="term-bar">
        <span className="term-dot" />
        <span className="term-agent">coder</span>
        <span className="term-sep">·</span>
        <span>engineering</span>
        <span className="term-sep">·</span>
        <span>claude-opus-4-8</span>
      </div>

      <div className="term-body">
        <div className="term-main" aria-hidden="true">
          {visible.map((l, i) => (
            <div key={i} className={CLASS[l.kind]}>
              {l.text}
              {streaming && i === visible.length - 1 && l.kind === "answer" ? (
                <span className="caret" />
              ) : null}
            </div>
          ))}
          {shown === 0 ? <span className="caret" /> : null}
        </div>

        <div className="term-side" aria-hidden="true">
          <h3>Todos</h3>
          <ul>
            {todos.map(([label, state]) => (
              <li
                key={label}
                data-done={state === "done"}
                data-active={state === "active"}
              >
                {state === "done" ? "✓ " : state === "active" ? "▸ " : "· "}
                {label}
              </li>
            ))}
          </ul>

          <h3>Active tools</h3>
          <ul>
            {tools.length ? (
              tools.map((t) => <li key={t}>{t}</li>)
            ) : (
              <li>none loaded</li>
            )}
          </ul>
        </div>
      </div>

      <div className="term-foot" aria-hidden="true">
        <span>{streaming ? "working" : "ready"}</span>
        <span className="meter">
          <span style={{ width: `${pct}%` }} />
        </span>
        <span>{pct}% context</span>
      </div>
    </div>
  );
}
