import InstallCommand from "./InstallCommand";
import Terminal from "./Terminal";

const DOCS = "https://docs.ziro-agent.com";
const REPO = "https://github.com/hRupanjan/ziro";

// Each row names a thing you can point at in the running product, not a benefit.
const SPEC: [string, React.ReactNode][] = [
  [
    "runs locally",
    <>
      SQLite and FAISS on your disk by default. Set <b>DATABASE_URL</b> and the
      same code moves to Postgres with pgvector.
    </>,
  ],
  [
    "one agent per folder",
    <>
      Persona, model, provider, tools, permissions, guardrails, and compaction
      are <b>YAML files you can read</b>, layered project over user over
      package.
    </>,
  ],
  [
    "tools on demand",
    <>
      The model searches a registry and loads only what a task needs, so a large
      tool surface costs almost nothing in context.
    </>,
  ],
  [
    "asks before acting",
    <>
      Shell and write access are <b>default deny</b>. A gated call pauses the
      turn for your approval, and headless runs fail closed.
    </>,
  ],
  [
    "keeps its own notes",
    <>
      Long-term memory per user and workspace, plus automatic compaction that
      folds old turns into a running summary instead of dropping them.
    </>,
  ],
  [
    "speaks MCP",
    <>
      Connect external servers over stdio, SSE, or streamable HTTP. Their tools
      join the same registry as everything else.
    </>,
  ],
];

export default function Home() {
  return (
    <>
      <div className="shell">
        <nav className="nav">
          <a className="nav-brand" href="/">
            <img src="/ziro-mark.svg" alt="" width={26} height={26} />
            ziro
          </a>
          <div className="nav-links">
            <a href={DOCS}>docs</a>
            <a href={REPO}>github</a>
          </div>
        </nav>

        <header className="hero">
          <div>
            <p className="eyebrow">Terminal agent runtime</p>
            <h1>
              An agent that runs on <em>your</em> machine.
            </h1>
            <p>
              Ziro keeps your conversations, memory, and files on your own disk.
              Everything that shapes how it behaves is a{" "}
              <strong>plain YAML file you can open</strong>, and it will not run
              a shell command or write to a file without asking.
            </p>
            <InstallCommand />
          </div>
          <Terminal />
        </header>
      </div>

      <div className="shell">
        <section className="spec">
          <h2>What you get</h2>
          <dl>
            {SPEC.map(([term, body]) => (
              <div key={term} style={{ display: "contents" }}>
                <dt>{term}</dt>
                <dd>{body}</dd>
              </div>
            ))}
          </dl>
        </section>

        <footer className="foot">
          <span>Ziro is open source. Run it, read it, change it.</span>
          <nav>
            <a href={DOCS}>documentation</a>
            <a href={`${DOCS}/installation`}>install</a>
            <a href={REPO}>source</a>
          </nav>
        </footer>
      </div>
    </>
  );
}
