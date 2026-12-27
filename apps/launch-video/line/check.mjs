// node line/check.mjs: the promises a still cannot show. For both formats, six
// times a second: no ink under a caption, and any moment can be asked for in any
// order. For the voices: nobody talks over anybody. Needs CANVAS, as stills.mjs.
import { createHash } from "node:crypto";
import { pathToFileURL } from "node:url";
import { DURATION, LINES, SAY } from "./cues.mjs";
import mouths from "./mouths.json" with { type: "json" };
import { film, layout } from "./film.mjs";
import { paperTile } from "./ink.mjs";
import { paint, SUB } from "./stage.mjs";

const { createCanvas } = await import(process.env.CANVAS ? pathToFileURL(process.env.CANVAS).href : "@napi-rs/canvas");
let bad = 0;
const fail = (m) => { bad++; console.log(m); };
const tall = process.argv.includes("--tall");
const { W, H } = layout(tall), c = createCanvas(W, H), g = c.getContext("2d"), tile = paperTile(createCanvas);
const { x, y, size, lead } = SUB[tall ? "portrait" : "landscape"];
const rest = () => new Promise(setImmediate); // the canvas gives its memory back only between turns
let run = null;
for (let t = 0; t < DURATION; t += 1 / 6) {
  const f = film(t, tall), lines = f.say?.split("|");
  if (!f.say) continue;
  await rest();
  paint(g, { W, H, tile, ...f, say: null });
  const n = Math.max(...(tall ? lines.map((s) => s.length) : [f.say.length])) * size * 0.52;
  const box = [x - 14, y - size * 0.8, Math.min(W - x, n + 28), size * 1.08 + (tall ? (lines.length - 1) * lead : 0)].map(Math.round);
  const d = g.getImageData(...box).data;
  let ink = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i] < 120 || (d[i + 2] < 100 && d[i + 1] > 200)) ink++;
  if (ink > 40) { if (run !== f.say) fail(`${tall ? "portrait" : "landscape"} ${t.toFixed(2)}: ${ink} px of drawing under "${f.say}"`); run = f.say; } else run = null;
}
const hash = async (t) => { await rest(); paint(g, { W, H, tile, ...film(t, tall) }); return createHash("sha1").update(g.getImageData(0, 0, W, H).data).digest("hex"); };
const T = Array.from({ length: 24 }, (_, i) => ((i + 0.4) / 24) * DURATION), A = [];
for (const t of T) A.push(await hash(t));
for (const i of T.map((_, i) => (i * 7) % 24)) if ((await hash(T[i])) !== A[i]) fail(`the picture at ${T[i].toFixed(2)} depends on what came before`);
const spokenFor = (f) => (mouths[f].findLastIndex((v) => v > 4) + 1) / 48; // without the breath after it
LINES.reduce((end, l) => { if (l.at < end - 0.001) fail(`"${l.say}" starts ${(end - l.at).toFixed(2)} s before the line before it is over`); return l.at + spokenFor(l.file); }, 0);
console.log(bad ? `${bad} problems` : `${tall ? "portrait" : "landscape"} ok, ${SAY.length} captions, ${LINES.length} lines, ${DURATION} s`);
process.exit(bad ? 1 : 0);
