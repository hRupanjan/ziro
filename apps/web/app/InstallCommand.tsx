"use client";

import { useEffect, useState } from "react";

const COMMANDS = {
  "macOS / Linux": "curl -fsSL https://ziro-agent.com/install.sh | bash",
  Windows: "iwr -useb https://ziro-agent.com/install.ps1 | iex",
} as const;

type Os = keyof typeof COMMANDS;

export default function InstallCommand() {
  const [os, setOs] = useState<Os>("macOS / Linux");
  const [copied, setCopied] = useState(false);

  // Preselect the tab that matches the visitor, so the command they see is the
  // one they can run.
  useEffect(() => {
    if (navigator.userAgent.includes("Windows")) setOs("Windows");
  }, []);

  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(t);
  }, [copied]);

  const command = COMMANDS[os];

  return (
    <div className="install">
      <div className="os-tabs" role="tablist" aria-label="Operating system">
        {(Object.keys(COMMANDS) as Os[]).map((key) => (
          <button
            key={key}
            role="tab"
            type="button"
            aria-selected={os === key}
            data-active={os === key}
            className="os-tab"
            onClick={() => setOs(key)}
          >
            {key}
          </button>
        ))}
      </div>

      <div className="cmd">
        <code>
          <span className="sigil">$ </span>
          {command}
        </code>
        <button
          type="button"
          className="copy"
          onClick={() => {
            navigator.clipboard.writeText(command).then(
              () => setCopied(true),
              () => setCopied(false),
            );
          }}
        >
          {copied ? "copied" : "copy"}
        </button>
      </div>

      <p className="install-note">
        Needs Python 3.11.9 or newer. Nothing else.{" "}
        <a href={os === "Windows" ? "/install.ps1" : "/install.sh"}>
          Read the script
        </a>{" "}
        before you run it.
      </p>
    </div>
  );
}
