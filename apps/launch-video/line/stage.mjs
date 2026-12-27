// Lays one picture: table, sheet, marker, ink, subtitle. The film and the style
// frames both draw through here.
import { INK, ink, marker, PAPER, TABLE, noise } from "./ink.mjs";

// One place, both sizes about as large as a phone's own headings.
export const SUB = {
  landscape: { x: 92, y: 1014, size: 86, lead: 0 },
  portrait: { x: 72, y: 1588, size: 94, lead: 100 },
};

/** Is the whole frame on the paper? Then there is no table to draw. */
const inside = ({ edge }, { x, y, z }, W, H) => {
  const xs = edge.map((q) => q[0]), ys = edge.map((q) => q[1]);
  return x - W / 2 / z > Math.min(...xs) + 30 && x + W / 2 / z < Math.max(...xs) - 30 && y - H / 2 / z > Math.min(...ys) + 40 && y + H / 2 / z < Math.max(...ys) - 30;
};

let paper = {}; // one pattern per canvas: making it copies the tile
export function paint(ctx, { W, H, tile, cam, marks = [], lines, sheet, say, type = [], typed = Infinity, boil = 0, shake = 1 }) {
  const format = W > H ? "landscape" : "portrait";
  if (sheet && inside(sheet, cam, W, H)) sheet = null;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = sheet ? TABLE : PAPER;
  ctx.fillRect(0, 0, W, H);
  const view = () => { ctx.translate(W / 2, H / 2); ctx.scale(cam.z, cam.z); ctx.translate(-cam.x, -cam.y); };
  ctx.save();
  view();
  if (paper.ctx !== ctx) paper = { ctx, pat: ctx.createPattern(tile, "repeat") };
  const { pat } = paper;
  if (sheet) {
    // The table: a few long grains, drawn once.
    ctx.strokeStyle = "rgba(70,48,24,.16)";
    ctx.lineWidth = 2.5;
    for (let i = 0; i < 90; i++) {
      ctx.beginPath();
      for (let k = 0; k <= 50; k++) ctx.lineTo(sheet.grain[0] + k * 200, sheet.grain[1] + i * 92 + noise(k / 3, i) * 34);
      ctx.stroke();
    }
    ctx.beginPath();
    sheet.edge.forEach(([x, y]) => ctx.lineTo(x, y));
    ctx.closePath();
    ctx.fillStyle = PAPER;
    ctx.fill();
    ctx.save();
    ctx.clip();
  }
  ctx.fillStyle = pat;
  const far = Math.hypot(W, H) / cam.z;
  ctx.fillRect(cam.x - far, cam.y - far, far * 2, far * 2);
  if (sheet) {
    ctx.restore();
    ctx.lineWidth = 2.5 / cam.z;
    ctx.strokeStyle = "#fbf7ee";
    ctx.beginPath();
    sheet.edge.forEach(([x, y]) => ctx.lineTo(x, y));
    ctx.closePath();
    ctx.stroke();
  }
  const on = (at, f) => { ctx.save(); if (at) ctx.translate(...at); f(); ctx.restore(); };
  for (const m of marks) on(m.at, () => marker(ctx, m.d, { ...m, boil }));
  let tip;
  for (const { line, at, ...o } of lines) on(at, () => { tip = ink(ctx, line, { boil, shake, zoom: cam.z, paper: pat, ...o }); });
  ctx.restore();
  // Type arrives a letter at a time, like everything else here that is written.
  let left = typed;
  for (const t of type) {
    if (left <= 0) break;
    ctx.fillStyle = t.color ?? INK;
    ctx.font = `${t.weight ?? 500} ${t.size}px "${t.mono ? "JetBrains Mono" : "Space Grotesk"}"`;
    if ("letterSpacing" in ctx) ctx.letterSpacing = `${(t.track ?? -0.03) * t.size}px`;
    ctx.fillText(t.say.slice(0, Math.floor(left)), t.x, t.y);
    left -= t.say.length * (t.quick ?? 1);
  }
  if (say) subtitle(ctx, format, say);
  return tip;
}

export function subtitle(ctx, format, say) {
  const { x, y, size, lead } = SUB[format];
  ctx.fillStyle = INK;
  ctx.font = `600 ${size}px "Space Grotesk"`;
  ctx.textBaseline = "alphabetic";
  if ("letterSpacing" in ctx) ctx.letterSpacing = `${-0.025 * size}px`;
  (lead ? say.split("|") : [say.replace("|", " ")]).forEach((t, i) => ctx.fillText(t, x, y + i * lead));
}
