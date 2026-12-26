import Film from "./Film";
import InstallCommand from "./InstallCommand";
import MotionGate from "./MotionGate";
import { Gimbal, GateScene, RulesScene, SteerScene, TeamScene, ToolsScene, WallScene } from "./scenes/art";
import "./scenes/scenes.css";

const DOCS = "https://docs.ziro-agent.com";
const REPO = "https://github.com/hRupanjan/ziro";

// Each caption finishes a thought the scene has already shown. `note` is only
// for a limit the reader must know.
const CHAPTERS: { id: string; caption: string; note?: string; href: string; Scene: () => React.ReactNode }[] = [
  { id: "rules", caption: "Every rule is a line you can edit.", href: "/guides/configuration", Scene: RulesScene },
  { id: "gate", caption: "Gated calls wait for you.", note: "Go on, decide this one.", href: "/guides/permissions", Scene: GateScene },
  { id: "wall", caption: "The sandbox keeps writes in your project.", note: "Opt-in, on Linux and macOS.", href: "/guides/shell-and-files", Scene: WallScene },
  { id: "team", caption: "Delegate freely. Helpers never outrank their lead.", href: "/concepts/subagents", Scene: TeamScene },
  { id: "tools", caption: "Tools load when a task needs them.", href: "/concepts/tools", Scene: ToolsScene },
];

// Everything else, two words at most each. Glyphs reuse the instrument: a solid
// dot is the agent, a ring is a boundary, a line is something moving.
const INDEX: [string, string, React.ReactNode][] = [
  ["Any model", "/guides/providers", <><circle cx="12" cy="12" r="10" /><circle className="f" cx="12" cy="2" r="2" /><circle className="f" cx="20.7" cy="17" r="2" /><circle className="f" cx="3.3" cy="17" r="2" /></>],
  ["MCP", "/guides/mcp", <><circle cx="8" cy="12" r="6" /><path d="M14,12H23" /><circle className="f" cx="8" cy="12" r="2.4" /></>],
  ["Claude Code plugins", "/guides/plugins", <><path d="M2,12a10,10 0 0 1 10,-10v6a4,4 0 0 0 0,8v6a10,10 0 0 1 -10,-10z" /><path className="f" d="M15,8h7v8h-7z" /></>],
  ["Skills", "/guides/skills", <><path d="M4,3h16M4,9h16M4,15h10" /><circle className="f" cx="18" cy="19" r="3" /></>],
  ["Memory", "/concepts/memory", <><circle cx="12" cy="12" r="10" /><circle cx="12" cy="12" r="6" /><circle className="f" cx="12" cy="12" r="2.6" /></>],
  ["Compaction", "/concepts/compaction", <><path d="M2,3l8,7M22,3l-8,7M2,21l8,-7M22,21l-8,-7" /><circle className="f" cx="12" cy="12" r="2.6" /></>],
  ["Workspaces", "/concepts/flavours", <><circle cx="8" cy="8" r="6" /><circle cx="16" cy="16" r="6" /><circle className="f" cx="12" cy="12" r="2" /></>],
  ["Modes", "/interfaces/commands", <><path d="M12,12L19,5" /><circle cx="12" cy="12" r="10" /><circle className="f" cx="12" cy="12" r="2.6" /></>],
  ["Background jobs", "/guides/background-jobs", <><circle cx="12" cy="12" r="10" strokeDasharray="4 3.85" /><circle className="f" cx="12" cy="12" r="2.6" /></>],
  ["Web search", "/guides/web", <><circle cx="10" cy="10" r="8" /><path d="M16,16l6,6" /><circle className="f" cx="10" cy="10" r="2.4" /></>],
  ["Guardrails", "/concepts/guardrails", <><path d="M5,1v22M19,1v22" /><circle className="f" cx="12" cy="12" r="3" /></>],
  ["Encrypted keys", "/guides/providers", <><circle cx="7" cy="12" r="5" /><path d="M12,12h11M19,12v5" /><circle className="f" cx="7" cy="12" r="1.8" /></>],
  ["Voice", "/guides/voice", <><path d="M3,9v6M8,4v16M13,7v10M18,2v20M23,10v4" /></>],
  ["Headless", "/interfaces/headless", <><path d="M3,5l7,7l-7,7" /><path d="M13,19h9" /></>],
  ["Python SDK", "/reference/sdk", <><path d="M8,3H3v18h5M16,3h5v18h-5" /><circle className="f" cx="12" cy="12" r="2.6" /></>],
  ["Postgres", "/reference/environment", <><ellipse cx="12" cy="5" rx="9" ry="3.4" /><path d="M3,5v14c0,4.5 18,4.5 18,0V5M3,12c0,4.5 18,4.5 18,0" /></>],
];

export default function Home() {
  return (
    <>
      <nav className="nav shell" aria-label="Main">
        <a className="nav-brand" href="/">
          <img src="/ziro-mark.svg" alt="" width={30} height={30} />
          ziro
        </a>
        <div className="nav-links">
          <a href={DOCS}>Docs</a>
          <a href={REPO}>GitHub</a>
        </div>
      </nav>

      <main>
        <div className="run shell">
          <header className="words hero" style={{ "--i": 1 } as React.CSSProperties}>
            <h1>An agent team that answers to you.</h1>
            <p>Ziro runs in your terminal, on your machine, by rules you can read and change.</p>
            <InstallCommand />
          </header>

          {CHAPTERS.map((c, i) => (
            <section key={c.id} className="words chapter" data-chapter={c.id} style={{ "--i": i + 2 } as React.CSSProperties}>
              <h2>
                <a href={DOCS + c.href}>{c.caption}</a>
              </h2>
              {c.note ? <p>{c.note}</p> : null}
            </section>
          ))}

          <div className="stages">
            <div className="stage stage-hero" data-on="" style={{ "--i": 1 } as React.CSSProperties}>
              <div className="stage-art">
                <Gimbal />
              </div>
            </div>
            {CHAPTERS.map(({ id, Scene }, i) => (
              <div key={id} className="stage" data-scene={id} style={{ "--i": i + 2 } as React.CSSProperties}>
                <Scene />
              </div>
            ))}
          </div>
        </div>

        <section className="steer shell" data-scene="steer">
          <h2>
            <a href={`${DOCS}/interfaces/commands`}>Steer it while it works.</a>
          </h2>
          <SteerScene />
        </section>

        <section className="film shell" id="film">
          <h2>See it move.</h2>
          <Film />
        </section>

        <section className="index">
          <div className="shell">
            <h2>Also on board</h2>
            <ul>
              {INDEX.map(([label, path, glyph]) => (
                <li key={label}>
                  <a href={DOCS + path}>
                    <svg viewBox="0 0 24 24" aria-hidden="true">{glyph}</svg>
                    {label}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="close">
          <div className="shell">
            <h2>Put it to work.</h2>
            <InstallCommand />
          </div>
          <div className="close-gimbal" data-scene="close">
            <Gimbal />
          </div>
        </section>
      </main>

      <footer className="foot shell">
        <span>MIT licensed</span>
        <nav aria-label="Footer">
          <a href={REPO}>GitHub</a>
          <a href={`${DOCS}/quickstart`}>Quickstart</a>
          <a href={DOCS}>Docs</a>
        </nav>
      </footer>

      <MotionGate />
    </>
  );
}
