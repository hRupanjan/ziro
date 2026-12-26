// The scenes as plain server-rendered markup, drawn in their FINISHED state.
// Without JavaScript or with reduced motion this is what people see, and it has
// to make sense on its own. timelines.ts rewinds it and plays it forward. The
// launch video (apps/launch-video) renders these same components.
import { arc, at, CX, CY, GATE, H, W, WALL, Z_PATH } from "./geometry";

const SEGMENTS = 36;
const STEP = 360 / SEGMENTS;

function Core() {
  return (
    <g className="core">
      <path className="core-z" d={Z_PATH} transform={`translate(${CX} ${CY}) scale(2.1) translate(-50 -50)`} />
    </g>
  );
}

/** The permission ring. The two leaves at the top are the gate. */
function GateRing({ dim }: { dim?: boolean }) {
  const seg = (i: number) => {
    const from = -90 + i * STEP;
    return <path key={i} className="seg" d={arc(from + 0.8, from + STEP - 0.8, GATE)} />;
  };
  const range = (a: number, b: number) => Array.from({ length: b - a }, (_, i) => seg(a + i));
  return (
    <g className="ring-gate" data-dim={dim || undefined}>
      <g className="leaf leaf-r">{range(0, 2)}</g>
      {range(2, SEGMENTS - 2)}
      <g className="leaf leaf-l">{range(SEGMENTS - 2, SEGMENTS)}</g>
    </g>
  );
}

/** The sandbox wall: a double line with graduations, like a housing. */
function WallRing({ dim }: { dim?: boolean }) {
  return (
    <g className="ring-wall" data-dim={dim || undefined}>
      {Array.from({ length: SEGMENTS }, (_, i) => {
        const a = -90 + i * STEP;
        const ticks = [0, 1, 2, 3].map((k) => {
          const [x1, y1] = at(a + (k * STEP) / 4, WALL - 7);
          const [x2, y2] = at(a + (k * STEP) / 4, k === 0 ? WALL + 7 : WALL - 1);
          return `M${x1},${y1}L${x2},${y2}`;
        });
        return (
          <path
            key={i}
            className="seg"
            d={arc(a, a + STEP, WALL + 7) + arc(a, a + STEP, WALL - 7) + ticks.join("")}
          />
        );
      })}
    </g>
  );
}

function Chip({ x, y, w, label, name }: { x: number; y: number; w: number; label: string; name: string }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <g className={`chip ${name}`}>
        <rect className="chip-box" x={-w / 2} y={-22} width={w} height={44} rx={6} />
        <text className="chip-text" textAnchor="middle" y={7}>
          {label}
        </text>
      </g>
    </g>
  );
}

function Art({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <svg className="art" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label}>
      {children}
    </svg>
  );
}

/** One <span> per character, so a line can be typed with opacity alone. */
export function Typed({ text, name }: { text: string; name?: string }) {
  return (
    <span className={`typed ${name ?? ""}`}>
      {Array.from(text).map((c, i) => (
        <span key={i} className="ch">
          {c}
        </span>
      ))}
    </span>
  );
}

/* ---------- 1. rules ---------- */

export function RulesScene() {
  return (
    <>
      <Art label="Two rules are added to a settings file. Each one draws a ring around the agent: a permission ring, then a sandbox wall.">
        <WallRing />
        <GateRing />
        <Core />
      </Art>
      <div className="panel panel-rules" aria-hidden="true">
        <p className="panel-title">~/.ziro/agents/coder/settings.yaml</p>
        <pre>
          <span className="yl"><i className="k">permissions</i>:</span>
          <span className="yl yl-ask">
            {"  "}
            <Typed name="ask" text="ask: [shell:run_shell, fs_write:*]" />
          </span>
          <span className="yl yl-shell"><i className="k">shell</i>:</span>
          <span className="yl yl-box">
            {"  "}
            <Typed name="box" text="mode: sandbox" />
          </span>
        </pre>
      </div>
    </>
  );
}

/* ---------- 2. gate ---------- */

export const CHOICES = [
  ["allow", "allow"],
  ["allow_session", "Allow for session"],
  ["deny", "deny"],
  ["allow_always", "allow_always"],
] as const;

export function GateScene() {
  return (
    <>
      <Art label="A shell command travels out from the agent, stops at the permission ring and waits. Once it is allowed, the ring opens and lets it through.">
        <WallRing dim />
        <GateRing />
        <Core />
        <path className="gate-halo" d={arc(-109.2, -70.8, GATE)} />
        <g transform={`translate(${CX} 72)`}>
          <g className="call">
            <Chip name="call-wait" x={0} y={0} w={144} label="npm test" />
            <Chip name="call-go" x={0} y={0} w={144} label="npm test" />
          </g>
        </g>
      </Art>
      <div className="panel panel-gate">
        <p className="panel-title">
          Approve tool call: <b>run_shell</b>
        </p>
        <div className="choices" role="group" aria-label="Decide what happens to the waiting command">
          {CHOICES.map(([id, label]) => (
            <button key={id} type="button" className="choice" data-choice={id}>
              {label}
            </button>
          ))}
        </div>
        <p className="verdict" role="status" />
      </div>
    </>
  );
}

/* ---------- 3. wall ---------- */

const NE = -45;
const NW = -135;

function Shot({ deg, name }: { deg: number; name: string }) {
  const [x1, y1] = at(deg, 78);
  const [x2, y2] = at(deg, WALL - 22);
  const [bx, by] = at(deg, WALL - 74);
  return (
    <g className={`shot ${name}`}>
      <line className="trail" x1={x1} y1={y1} x2={x2} y2={y2} />
      <path className="hit" d={arc(deg - 11, deg + 11, WALL)} />
      <path className="ripple" d={arc(deg - 8, deg + 8, WALL - 26)} />
      <g transform={`translate(${bx} ${by})`}>
        <g className="bullet">
          <circle r={15} />
          <path d="M-5,-5L5,5M5,-5L-5,5" />
        </g>
      </g>
    </g>
  );
}

export function WallScene() {
  const [dx, dy] = [CX, CY + 188];
  return (
    <>
      <Art label="Inside the sandbox a build writes to the project folder. A command reaching for the SSH keys and one reaching for the network both hit the wall and stop.">
        <WallRing />
        <Core />
        <text className="place" x={W - 2} y={52} textAnchor="end">~/.ssh</text>
        <text className="place" x={2} y={52}>example.com</text>
        <Shot deg={NE} name="shot-a" />
        <Shot deg={NW} name="shot-b" />
        <line className="trail trail-ok" x1={CX} y1={CY + 64} x2={CX} y2={dy - 26} />
        <Chip name="landed" x={dx} y={dy} w={112} label="./dist" />
      </Art>
      <div className="panel panel-log" aria-hidden="true">
        {[
          ["npm run build", "wrote ./dist", "ok"],
          ["cat ~/.ssh/id_ed25519", "blocked", "no"],
          ["curl example.com", "blocked", "no"],
        ].map(([cmd, out, state]) => (
          <p key={cmd} className="log">
            <span>
              <i className="k">$ </i>
              {cmd}
            </span>
            <span className="log-out" data-state={state}>{out}</span>
          </p>
        ))}
      </div>
    </>
  );
}

/* ---------- 4. team ---------- */

const HELPERS = [
  ["planner", -90],
  ["tester", 30],
  ["reviewer", 150],
] as const;

export function TeamScene() {
  return (
    <>
      <Art label="The lead agent hands work to a planner, a tester and a reviewer. All three stay inside the lead's own ring, finish, and report back.">
        <WallRing />
        <Core />
        {HELPERS.map(([name, deg]) => {
          const [hx, hy] = at(deg, 176);
          const [x1, y1] = at(deg, 72);
          const [x2, y2] = at(deg, 112);
          return (
            <g key={name} className="helper" data-deg={deg}>
              <line className="tether" x1={x1} y1={y1} x2={x2} y2={y2} />
              <g transform={`translate(${hx} ${hy})`}>
                <g className="helper-body">
                  <circle className="helper-ring" r={60} />
                  <g className="helper-spin">
                    <path d={arc(-60, 60, 60, 0, 0)} />
                  </g>
                  <circle className="helper-done" r={60} />
                  <text className="chip-text" textAnchor="middle" y={7}>{name}</text>
                </g>
              </g>
              <circle className="job" cx={CX} cy={CY} r={8} />
            </g>
          );
        })}
      </Art>
      <div className="panel panel-log" aria-hidden="true">
        <p className="log">
          <span><i className="k">● </i>dispatch_subagents</span>
        </p>
        {["planner", "tester", "reviewer"].map((h) => (
          <p key={h} className="log log-sub">
            <span>{h}</span>
            <span className="log-out" data-state="ok">reported back</span>
          </p>
        ))}
      </div>
    </>
  );
}

/* ---------- 5. tools ---------- */

// A fixed scatter (golden-angle spiral) rather than Math.random, so the server,
// the browser and every video frame agree.
const FIELD = Array.from({ length: 190 }, (_, i) => {
  const deg = (i * 137.508) % 360;
  const [x, y] = at(deg, 212 + 210 * Math.sqrt((i + 0.5) / 190));
  return { x, y, deg };
}).filter((d) => d.x > 6 && d.x < W - 6 && d.y > 6 && d.y < H - 6);

export const PICKED = [
  { name: "pick-a", label: "web_fetch", w: 152, home: at(-28, GATE), from: at(-40, 330) },
  { name: "pick-b", label: "web_search", w: 164, home: at(152, GATE), from: at(142, 330) },
];

export function ToolsScene() {
  return (
    <>
      <Art label="Dozens of tools sit outside the ring, unused. The agent searches, two of them fly in and dock, and the rest stay outside.">
        <g className="sweep">
          <path d={`M${CX},${CY}L${at(-8, 330).join(",")}A330,330 0 0 1 ${at(8, 330).join(",")}Z`} />
        </g>
        <g className="field">
          {FIELD.map((d, i) => (
            <circle key={i} className="tool" data-deg={d.deg.toFixed(1)} cx={d.x} cy={d.y} r={4} />
          ))}
        </g>
        <GateRing />
        <Core />
        {PICKED.map((p) => (
          <g key={p.name}>
            <circle className={`tool-hole ${p.name}-hole`} cx={p.from[0]} cy={p.from[1]} r={9} />
            <Chip name={p.name} x={p.home[0]} y={p.home[1]} w={p.w} label={p.label} />
          </g>
        ))}
      </Art>
      <div className="panel panel-log" aria-hidden="true">
        <p className="log">
          <span><i className="k">● </i>search_tools(&quot;look it up online&quot;)</span>
        </p>
        <p className="log">
          <span><i className="k">● </i>load_tools</span>
          <span className="log-out" data-state="ok">web_search, web_fetch</span>
        </p>
      </div>
    </>
  );
}

/* ---------- 6. steer: the real thing, in the terminal ---------- */

export function SteerScene() {
  return (
    <div
      className="tui"
      role="img"
      aria-label="A turn is running in the Ziro terminal. The user types /steer, the turn changes direction without starting over, and finishes on the new course."
    >
      <div className="tui-bar">
        <span className="tui-dot" />
        <b>coder</b>
        <span>engineering</span>
        <span className="tui-model">claude-opus-4-8</span>
      </div>
      <div className="tui-body">
        <p className="tui-row tui-user"><i className="k">&gt; </i>move the client to the new API</p>
        <div className="lanes">
          <span className="rail rail-a" />
          <span className="rail rail-ghost" />
          <svg className="rail-bend" viewBox="0 0 100 48" preserveAspectRatio="none">
            <path d="M0,0 C0,20 3,24 10,24 L90,24 C97,24 100,28 100,48" vectorEffect="non-scaling-stroke" />
          </svg>
          <span className="rail rail-b" />
          <p className="tui-row la r1"><i className="node" />read_file src/client.ts</p>
          <p className="tui-row la r2"><i className="node" />read_file src/api/v1.ts</p>
          <p className="tui-row la r4 ghost"><i className="node" />edit_file src/api/v1.ts</p>
          <p className="tui-row la r5 ghost"><i className="node" />delete src/legacy</p>
          <p className="tui-row lb r4"><i className="node" />write_file src/api/v2.ts</p>
          <p className="tui-row lb r5"><i className="node" />run_shell npm test</p>
          <p className="tui-row lb r6 tui-answer"><i className="node node-end" />v2 is in. v1 still passes.</p>
        </div>
      </div>
      <div className="tui-input">
        <i className="k">&gt; </i>
        <Typed name="steer-line" text="/steer add v2 next to it, keep v1" />
        <span className="tui-caret" />
      </div>
    </div>
  );
}

/* ---------- the gimbal: the mark, as an object ---------- */

function RingFace({ r, w, ticks, pins }: { r: number; w: number; ticks: number; pins?: boolean }) {
  const inner = r - w;
  return (
    <svg viewBox="-100 -100 200 200">
      <linearGradient id="lit" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stopColor="#4a514b" />
        <stop offset="0.35" stopColor="#1d211e" />
        <stop offset="0.65" stopColor="#1d211e" />
        <stop offset="1" stopColor="#3a403b" />
      </linearGradient>
      <circle className="rf-band" r={(r + inner) / 2} strokeWidth={w} />
      <circle className="rf-edge" r={r} />
      <circle className="rf-edge rf-edge-in" r={inner} />
      <path
        className="rf-ticks"
        d={Array.from({ length: ticks }, (_, i) => {
          const a = (i * 360) / ticks;
          const [x1, y1] = at(a, r - 1, 0, 0);
          const [x2, y2] = at(a, i % 5 ? r - w * 0.4 : r - w * 0.75, 0, 0);
          return `M${x1},${y1}L${x2},${y2}`;
        }).join("")}
      />
      {pins ? (
        <>
          <circle className="rf-pin" cx={-(r + inner) / 2} r={6.5} />
          <circle className="rf-pin" cx={(r + inner) / 2} r={6.5} />
        </>
      ) : null}
    </svg>
  );
}

function RingEdge({ r, w }: { r: number; w: number }) {
  return (
    <svg viewBox="-100 -100 200 200">
      <circle className="rf-side" r={r - w / 2} strokeWidth={w} />
    </svg>
  );
}

const RINGS = [
  { name: "g-outer", r: 99, w: 7, ticks: 120 },
  { name: "g-mid", r: 99, w: 8, ticks: 90 },
  { name: "g-inner", r: 99, w: 9, ticks: 60, pins: true },
];

export function Gimbal() {
  return (
    <div className="gimbal" aria-hidden="true">
      <div className="g-tilt">
        {RINGS.map(({ name, ...ring }) => (
          <div key={name} className={`g-ring ${name}`}>
            <RingFace {...ring} />
            <RingEdge r={ring.r} w={ring.w} />
            <RingEdge r={ring.r} w={ring.w} />
            <RingFace {...ring} />
          </div>
        ))}
        <div className="g-core">
          {[0, 1, 2, 3].map((i) => (
            <svg key={i} viewBox="20 24 60 52">
              <path d={Z_PATH} />
            </svg>
          ))}
        </div>
      </div>
    </div>
  );
}
