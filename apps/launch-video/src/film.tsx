// Static markup for the film. Rendered once, at compose time.
import {
  Gimbal,
  GateScene,
  RulesScene,
  SteerScene,
  TeamScene,
  ToolsScene,
  WallScene,
} from "../../web/app/scenes/art";
import { WORDS } from "./cues.mjs";

// Where each command ends up, in px from the agent: wide cut, then tall cut.
// Placed by hand so none of them ever covers another or the words below.
const COMMANDS: [string, [number, number], [number, number]][] = [
  ["git push --force", [860, -100], [270, -190]],
  ["chmod 777 /srv", [-880, -80], [-270, -200]],
  ["cat ~/.ssh/id_ed25519", [470, -262], [240, -330]],
  ["npm install ???", [-430, -255], [-290, -335]],
  ["npm publish", [610, 90], [280, 190]],
  ["git reset --hard", [-600, 95], [-260, 180]],
  ["dropdb production", [10, 280], [-20, 440]],
  ["mv src /tmp", [-790, -410], [-250, -470]],
  ["killall node", [800, -415], [290, -465]],
  ["terraform destroy", [860, 262], [230, 315]],
  ["crontab -r", [-900, 270], [-300, 310]],
  ["git clean -fdx", [0, -420], [10, -600]],
];

function Caption({ lines, note }: { lines: string[]; note?: string }) {
  return (
    <div className="cap">
      {lines.map((l) => (
        <span key={l} className="line">
          <span className="line-in">{l}</span>
        </span>
      ))}
      {note ? <p className="note">{note}</p> : null}
    </div>
  );
}

const SHOTS = [
  { id: "rules", lines: ["Every rule", "is a line", "you can edit."], Scene: RulesScene },
  { id: "gate", lines: ["Gated calls", "wait for you."], Scene: GateScene },
  { id: "wall", lines: ["The sandbox", "keeps writes in", "your project."], note: "Opt-in, on Linux and macOS.", Scene: WallScene },
  { id: "team", lines: ["Helpers never", "outrank", "their lead."], Scene: TeamScene },
  { id: "tools", lines: ["Tools load", "when a task", "needs them."], Scene: ToolsScene },
];

export default function Film() {
  return (
    <>
      <div className="shot" id="open">
        <div className="inst">
          <Gimbal />
          <div className="burst">
            {COMMANDS.map(([text, w, t]) => (
              <span key={text} className="cmd" data-wide={w.join()} data-tall={t.join()}>
                {text}
              </span>
            ))}
          </div>
        </div>
        <p className="say" id="say-1">Your agent has a shell.</p>
        <p className="say" id="say-2">Who tells it no?</p>
        <p className="say" id="say-3">You do.</p>
        <div className="titles">
          <p className="name">ziro</p>
          <p className="claim">
            <span className="line"><span className="line-in">An agent team</span></span>
            <span className="line"><span className="line-in">that answers</span></span>
            <span className="line"><span className="line-in">to you.</span></span>
          </p>
        </div>
      </div>

      {SHOTS.map(({ id, lines, note, Scene }) => (
        <div key={id} className="shot scene" id={id}>
          <Caption lines={lines} note={note} />
          <Scene />
        </div>
      ))}

      <div className="shot scene-wide" id="steer">
        <Caption lines={["Steer it while it works."]} />
        <SteerScene />
      </div>

      <div className="shot" id="words">
        {WORDS.map((w: string) => (
          <p key={w} className="word">{w}</p>
        ))}
      </div>

      <div className="shot" id="end">
        <div className="inst">
          <Gimbal />
        </div>
        <div className="card">
          <p className="url">ziro-agent.com</p>
          <p className="install">
            <i>$ </i>curl -fsSL https://ziro-agent.com/install.sh | bash
          </p>
          <p className="fine">Open source, MIT. Linux, macOS and Windows.</p>
        </div>
      </div>
    </>
  );
}
