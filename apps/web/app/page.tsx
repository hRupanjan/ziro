import Dial from "./Dial";
import Film from "./Film";
import InstallCommand from "./InstallCommand";
import MotionGate from "./MotionGate";
import { SteerRun } from "./SteerRun";
import { Gimbal, GateScene, RulesScene, SteerScene, TeamScene, ToolsScene, WallScene } from "./scenes/art";
import "./scenes/scenes.css";
import "./story.css";

const DOCS = "https://docs.ziro-agent.com";
const REPO = "https://github.com/hRupanjan/ziro";
const PYPI = "https://pypi.org/project/ziro/";

// Each caption finishes a thought the scene has already shown. `note` is only
// for a limit the reader must know.
// `id` is both the anchor and the name in the marker.
const CHAPTERS: { id: string; scene: string; caption: string; note?: string; href: string; Scene: () => React.ReactNode }[] = [
  { id: "rules", scene: "rules", caption: "Every rule is a line you can edit.", href: "/guides/configuration", Scene: RulesScene },
  { id: "gate", scene: "gate", caption: "Gated calls wait for you.", note: "Go on, decide this one.", href: "/guides/permissions", Scene: GateScene },
  { id: "sandbox", scene: "wall", caption: "The sandbox keeps writes in your project.", note: "Opt-in, on Linux and macOS.", href: "/guides/shell-and-files", Scene: WallScene },
  { id: "helpers", scene: "team", caption: "Delegate freely. Helpers never outrank their lead.", href: "/concepts/subagents", Scene: TeamScene },
  { id: "tools", scene: "tools", caption: "Tools load when a task needs them.", href: "/concepts/tools", Scene: ToolsScene },
];

// Everything else, two words at most each. Glyphs reuse the instrument: a solid
// dot is the agent, a ring is a boundary, a line is something moving. The `i-`
// parts act out what the feature does (globals.css), and rest exactly as drawn.
const INDEX: [string, string, React.ReactNode][] = [
  ["Any model", "/guides/providers", <><circle cx="12" cy="12" r="10" /><circle className="f i-orbit" cx="12" cy="2" r="2" /><circle className="f i-orbit" cx="20.7" cy="17" r="2" /><circle className="f i-orbit" cx="3.3" cy="17" r="2" /></>],
  ["MCP", "/guides/mcp", <><circle cx="8" cy="12" r="6" /><path className="i-plug" d="M14,12H23" /><circle className="f i-live" cx="8" cy="12" r="2.4" /></>],
  ["Claude Code plugins", "/guides/plugins", <><path className="i-socket" d="M2,12a10,10 0 0 1 10,-10v6a4,4 0 0 0 0,8v6a10,10 0 0 1 -10,-10z" /><path className="f i-dock" d="M15,8h7v8h-7z" /></>],
  ["Skills", "/guides/skills", <><path className="i-write" pathLength={1} d="M4,3h16" /><path className="i-write" pathLength={1} d="M4,9h16" /><path className="i-write" pathLength={1} d="M4,15h10" /><circle className="f i-drop" cx="18" cy="19" r="3" /></>],
  ["Memory", "/concepts/memory", <><circle className="i-ripple" cx="12" cy="12" r="10" /><circle className="i-ripple" cx="12" cy="12" r="6" /><circle className="f i-beat" cx="12" cy="12" r="2.6" /></>],
  ["Compaction", "/concepts/compaction", <><path className="i-squeeze" d="M2,3l8,7M22,3l-8,7M2,21l8,-7M22,21l-8,-7" /><circle className="f i-dense" cx="12" cy="12" r="2.6" /></>],
  ["Workspaces", "/concepts/flavours", <><circle className="i-part" cx="8" cy="8" r="6" /><circle className="i-part" cx="16" cy="16" r="6" /><circle className="f i-visit" cx="12" cy="12" r="2" /></>],
  ["Modes", "/interfaces/commands", <><path className="i-needle" d="M12,12L19,5" /><circle cx="12" cy="12" r="10" /><circle className="f" cx="12" cy="12" r="2.6" /></>],
  ["Background jobs", "/guides/background-jobs", <><circle className="i-turn" cx="12" cy="12" r="10" strokeDasharray="4 3.85" /><circle className="f" cx="12" cy="12" r="2.6" /></>],
  ["Web search", "/guides/web", <><g className="i-scan"><circle cx="10" cy="10" r="8" /><path d="M16,16l6,6" /></g><circle className="f i-found" cx="10" cy="10" r="2.4" /></>],
  ["Guardrails", "/concepts/guardrails", <><path className="i-rail" d="M5,1v22" /><path className="i-rail" d="M19,1v22" /><circle className="f i-stopped" cx="12" cy="12" r="3" /></>],
  ["Encrypted keys", "/guides/providers", <><g className="i-key"><circle className="i-bow" cx="7" cy="12" r="5" /><path d="M12,12h11" /><path className="i-bit" d="M19,12v5" /><circle className="f" cx="7" cy="12" r="1.8" /></g></>],
  ["Voice", "/guides/voice", <><path className="i-level" d="M3,9v6" /><path className="i-level" d="M8,4v16" /><path className="i-level" d="M13,7v10" /><path className="i-level" d="M18,2v20" /><path className="i-level" d="M23,10v4" /></>],
  ["Headless", "/interfaces/headless", <><path className="i-write" pathLength={1} d="M3,5l7,7l-7,7" /><path className="i-cursor" d="M13,19h9" /></>],
  ["Python SDK", "/reference/sdk", <><path className="i-open" d="M8,3H3v18h5" /><path className="i-open" d="M16,3h5v18h-5" /><circle className="f i-out" cx="12" cy="12" r="2.6" /></>],
  ["Postgres", "/reference/environment", <><ellipse className="i-stack" cx="12" cy="5" rx="9" ry="3.4" /><path className="i-stack" d="M3,5v7c0,4.5 18,4.5 18,0V5" /><path className="i-stack" d="M3,12v7c0,4.5 18,4.5 18,0V12" /></>],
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

      <Dial marks={["Start", ...CHAPTERS.map((c) => c.id), "steer"]} />
      <div className="controls" />

      <main>
        <div className="story">
          <section id="top" className="hero" data-spot>
            <div className="plate shell">
              <header className="words">
                <h1>An agent team that answers to you.</h1>
                <p>Open-source AI agents for your terminal, run by rules you can read and change.</p>
                <InstallCommand />
              </header>
            </div>
          </section>

          {/* The gimbal sits beside or below the words above. With motion on it
              then stays for the whole story and turns one scene into the next. */}
          <div className="rig">
            <div className="rig-hold">
              <div className="plate shell">
                <div className="cell">
                  <Gimbal />
                </div>
              </div>
            </div>
          </div>

          {CHAPTERS.map(({ id, scene, caption, note, href, Scene }) => (
            <section key={id} id={id} className="chapter" data-scene={scene} data-spot>
              <div className="frame">
                <div className="plate shell">
                  <div className="words">
                    <h2>
                      <a href={DOCS + href}>{caption}</a>
                    </h2>
                    {note ? <p>{note}</p> : null}
                  </div>
                  <div className="stage">
                    <Scene />
                  </div>
                </div>
              </div>
            </section>
          ))}

          <section id="steer" className="chapter steer" data-scene="steer" data-spot>
            <div className="frame">
              <div className="plate shell">
                <h2 className="words">
                  <a href={`${DOCS}/interfaces/commands`}>Steer it while it works.</a>
                </h2>
                <SteerRun />
                <div className="steer-still">
                  <SteerScene />
                </div>
              </div>
            </div>
          </section>
        </div>

        <section className="film shell" id="film" data-spot>
          <h2>Sound familiar?</h2>
          <Film />
        </section>

        <section className="index" data-spot>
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

        <section className="close shell" data-spot>
          <div>
            <h2>Put it to work.</h2>
            <InstallCommand />
          </div>
          <div className="cell" data-scene="close">
            <Gimbal />
            {/* Where the pause and sound buttons come to rest. */}
            <span className="berth" />
          </div>
        </section>
      </main>

      <footer className="foot shell">
        <span>
          MIT licensed. Built by <a href="https://www.hrupanjan.in">Rupanjan Hari</a>
        </span>
        <nav aria-label="Footer">
          <a href={REPO}>GitHub</a>
          <a href={PYPI}>PyPI</a>
          <a href={`${DOCS}/quickstart`}>Quickstart</a>
          <a href={DOCS}>Docs</a>
        </nav>
      </footer>

      <MotionGate />
    </>
  );
}
