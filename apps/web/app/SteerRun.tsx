// The /steer turn as one long line that scrolling travels along. Only shown when
// motion is on; otherwise the page shows SteerScene, which fits without moving.
// Positions are in em, so nothing has to be measured.
import { Typed } from "./scenes/art";
import { Z_PATH } from "./scenes/geometry";

export const RUN = { start: 5, bend: 48, drop: 6, end: 106, laneA: 5.6, width: 124 };
const LANE_B = RUN.laneA + RUN.drop;

const STEPS: { x: number; text: string; kind?: "old" | "word" | "end" }[] = [
  { x: 11, text: "read_file src/client.ts" },
  { x: 29, text: "read_file src/api/v1.ts" },
  { x: RUN.bend, text: "/steer", kind: "word" },
  { x: 61, text: "edit_file src/api/v1.ts", kind: "old" },
  { x: 81, text: "delete src/legacy", kind: "old" },
  { x: 64, text: "write_file src/api/v2.ts" },
  { x: 86, text: "run_shell npm test" },
  { x: RUN.end, text: "v2 is in. v1 still passes.", kind: "end" },
];

export function SteerRun() {
  return (
    <div
      className="tui run"
      role="img"
      aria-label="A turn is running in the Ziro terminal. The user types /steer, the turn changes direction without starting over, and finishes on the new course."
    >
      <div className="tui-bar">
        <span className="tui-dot" />
        <b>coder</b>
        <span>engineering</span>
        <span className="tui-model">claude-opus-4-8</span>
      </div>
      <div className="run-view">
        <p className="run-ask"><i className="k">&gt; </i>move the client to the new API</p>
        {/* Moving one box by its own width and the next by its own gives "track
            minus window" without measuring either. */}
        <div className="run-pan">
          <div className="run-track" style={{ width: `${RUN.width}em` }}>
            <span className="run-rail run-plan" style={{ left: `${RUN.bend}em`, top: `${RUN.laneA}em`, width: "52em" }} />
            <span className="run-rail run-a" style={{ left: `${RUN.start}em`, top: `${RUN.laneA}em`, width: `${RUN.bend - RUN.start}em` }} />
            <span className="run-rail run-turn" style={{ left: `${RUN.bend}em`, top: `${RUN.laneA}em`, width: `${RUN.drop * Math.SQRT2}em` }} />
            <span className="run-rail run-b" style={{ left: `${RUN.bend + RUN.drop}em`, top: `${LANE_B}em`, width: `${RUN.end - RUN.bend - RUN.drop}em` }} />
            {STEPS.map(({ x, text, kind }) => (
              <p
                key={x}
                className={`run-step ${kind ?? "did"}`}
                data-x={x}
                style={{ left: `${x}em`, top: `${kind === "old" || x <= RUN.bend ? RUN.laneA : LANE_B}em` }}
              >
                <i className="run-node" />
                <span>{text}{kind === "old" ? <i className="run-strike" /> : null}</span>
              </p>
            ))}
            <svg className="run-head" viewBox="-100 -100 200 200" style={{ top: `${RUN.laneA}em` }}>
              <circle r="92" />
              <path d={Z_PATH} transform="scale(1.24) translate(-50 -50)" />
            </svg>
          </div>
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
