// node line/stills.mjs OUT.jpg [--tall] [--cols N] [--w PX] [--raw] TIME [TIME ...] | FROM..TO/STEP
// Draws moments of the film without a browser, as one contact sheet. `--raw`
// leaves out the time stamps. Needs @napi-rs/canvas (MIT), which is not a
// dependency of the workspace: point CANVAS at an installed copy.
import { writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { film, layout } from "./film.mjs";
import { paperTile } from "./ink.mjs";
import { paint } from "./stage.mjs";

const { createCanvas, GlobalFonts } = await import(process.env.CANVAS ? pathToFileURL(process.env.CANVAS).href : "@napi-rs/canvas");
const require = createRequire(import.meta.url);
for (const [name, f] of [["Space Grotesk", "space-grotesk"], ["JetBrains Mono", "jetbrains-mono"]]) GlobalFonts.registerFromPath(require.resolve(`@fontsource-variable/${f}/files/${f}-latin-wght-normal.woff2`), name);
const args = process.argv.slice(2), take = (n, d) => { const i = args.indexOf(n); return i < 0 ? d : Number(args.splice(i, 2)[1]); }, has = (n) => { const i = args.indexOf(n); if (i >= 0) args.splice(i, 1); return i >= 0; };
const tall = has("--tall"), raw = has("--raw"), cols = take("--cols", 4), w = take("--w", tall ? 360 : 640);
const [out, ...spec] = args;
const times = spec.flatMap((q) => { const m = q.match(/^([\d.]+)\.\.([\d.]+)\/([\d.]+)$/); return m ? Array.from({ length: Math.floor((m[2] - m[1]) / m[3] + 1e-6) + 1 }, (_, i) => +m[1] + i * m[3]) : [Number(q)]; });
const { W, H } = layout(tall), h = Math.round((w * H) / W), gap = 8;
const page = createCanvas(cols * (w + gap) + gap, Math.ceil(times.length / cols) * (h + gap) + gap), g = page.getContext("2d");
g.fillStyle = "#78706a"; g.fillRect(0, 0, page.width, page.height);
const c = createCanvas(W, H), tile = paperTile(createCanvas);
times.forEach((t, i) => {
  paint(c.getContext("2d"), { W, H, tile, ...film(t, tall) });
  const x = gap + (i % cols) * (w + gap), y = gap + Math.floor(i / cols) * (h + gap);
  g.drawImage(c, x, y, w, h);
  if (!raw) { g.fillStyle = "#c22"; g.font = "18px Arial"; g.fillText(t.toFixed(2), x + 6, y + 18); }
});
writeFileSync(out, out.endsWith(".png") ? page.toBuffer("image/png") : page.toBuffer("image/jpeg", 88));
