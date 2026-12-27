// The drawing, story by story. Every function takes the line where it is and
// leaves it further on, so any run of them is still one line. Units are the
// pixels of a 1920 wide frame at zoom 1; the ground is y = 0, up is negative.
import { clamp, hash, lerp, Line, noise } from "./ink.mjs";
import { measure, write } from "./hand.mjs";
import { you } from "./you.mjs";

const TAU = Math.PI * 2;

/** An imperfect circle: it does not quite meet itself, and it overshoots. */
export const round = (line, cx, cy, r, { from = -TAU / 4, turns = 1.08, squash = 1, w = 1, seed = 1, dir = 1 } = {}) => {
  const n = Math.round(14 * turns);
  for (let i = 0; i <= n; i++) {
    const a = from + dir * TAU * turns * (i / n);
    const q = r * (1 + 0.035 * Math.sin(2 * a + seed) + 0.02 * Math.sin(3 * a + seed * 2) + 0.045 * (i / n - 0.5));
    line.add(cx + Math.cos(a) * q, cy + Math.sin(a) * q * squash, w);
  }
  return line;
};

/* ---------- 1. five minutes ---------- */

export const FILE_X = [10, 86, 164, 240, 316];
const FILE_W = [62, 64, 60, 62, 104];
const FILE_H = [148, 172, 138, 166, 158];
const LIP = -128; // the front edge of the folder, which hides the feet of the files

/** One file: up, over, the folded corner, down, and what is written on it. */
const file = (i, up = 0) => {
  const x = FILE_X[i], w = FILE_W[i], h = FILE_H[i] + up, t = [-4, 5, -2, 6, 2][i];
  const p = (a, b, q = 1, c = false) => ({ x: x + a + t * (-b / 150), y: LIP + b, w: q, c });
  const squiggle = (x0, y, len) => Array.from({ length: 9 }, (_, k) => p(x0 + (len * k) / 8, y + (k % 2 ? -5 : 4) + noise(k, i * 9) * 2, 0.62));
  const out = [p(0, 4), p(-1, -h * 0.5), p(1, -h, 1.1, true), p(w * 0.4, -h - 3), p(w - 21, -h - 1, 1, true), p(w - 22, -h + 17, 0.7, true), p(w - 1, -h + 20, 1.1, true), p(w - 20, -h + 1, 0.7, true), p(w - 2, -h + 20, 0.5), p(w, -h * 0.55), p(w - 2, -h * 0.3, 0.9)];
  if (i < 4) out.push(p(w - 8, -h * 0.5, 0.12), p(20, -h + 44, 0.12), ...squiggle(13, -h + 46, 34), p(38, -h + 58, 0.12), p(12, -h + 66, 0.12), ...squiggle(13, -h + 68, 22 + (i % 3) * 7), p(w - 12, -h * 0.4, 0.12));
  else {
    // The to-do list says so, and has two boxes nobody has ticked.
    const l = new Line();
    l.add(w - 6, -h * 0.55, 0.1).add(w - 5, -h + 30, 0.08).add(12, -h + 32, 0.08);
    write(l, "todo", 8, -h + 62, 0.98, { press: 0.85, slant: 0.05 });
    for (const y of [88, 118]) l.add(6, -h + y - 12, 0.08).add(10, -h + y - 9, 0.8, true).add(10, -h + y + 7, 0.8, true).add(26, -h + y + 7, 0.8, true).add(26, -h + y - 9, 0.8, true).add(11, -h + y - 9, 0.8, true).add(28, -h + y - 4, 0.08).add(38, -h + y, 0.7).add(54, -h + y - 5, 0.7).add(70, -h + y + 1, 0.7).add(88, -h + y - 3, 0.7);
    for (const q of l.p) out.push(p(q.x, q.y, q.w, q.c));
  }
  out.push(p(w - 2, -h * 0.2, 0.9), p(w - 1, 2));
  return out;
};

/**
 * A file being pulled out by its own thread. `u` 0 is a file, 1 is a straight
 * thread. The outline is used up from its loose end, as knitting is, and the
 * part already pulled hangs taut between there and where it leaves.
 */
const unravel = (line, i, X, Y, u, twang, up) => {
  const pts = file(i, up);
  if (u <= 0) { line.draw(pts, X, Y); return; }
  const one = new Line();
  one.draw(pts);
  const s = one.sample();
  const keep = one.length * (1 - u);
  const out = pts[pts.length - 1], back = pts[0];
  let last = s[0];
  s.forEach((q, k) => { if (q.at <= keep && k % 3 === 0) { line.add(X + q.x, Y + q.y, q.w); last = q; } });
  const n = 7;
  for (let k = 1; k <= n; k++) {
    const v = k / n;
    const x = lerp(u >= 1 ? back.x : last.x, out.x, v), y = lerp(u >= 1 ? back.y : last.y, out.y, v);
    line.add(X + x, Y + y + Math.sin(v * Math.PI) * twang * (k % 2 ? 1 : -0.6), 0.8);
  }
};

/**
 * The clock, the ground, you, the table, the folder. `o.pose` is you, at `o.x`;
 * `o.min` is minutes past; `o.pull` and `o.twang` are one number per file.
 */
export function five(line, o) {
  const { clock = [250, -690], cr = 128, min = 0, x = 430, pose, f = 1, step = 0, table = [800, -232, 640], pull = [], twang = [], top = -1100, s = 1 } = o;
  const [cx, cy] = clock;
  /* the clock hangs from the edge of the page by the line it is made of */
  line.mark("clock").add(cx - 60, top, 0.8).add(cx - 26, cy - cr - 210, 0.9).add(cx - 6, cy - cr - 40);
  round(line, cx, cy, cr, { from: -TAU / 4 - 0.05, turns: 1.1, seed: 2 });
  const hand = (a, len, w) => {
    const c = Math.cos(a), s = Math.sin(a);
    line.add(cx + c * len, cy + s * len, w, true).add(cx + 2, cy + 2, w * 0.9);
  };
  const tick = (a) => { const c = Math.cos(a), s = Math.sin(a); line.add(cx + c * cr * 0.8, cy + s * cr * 0.8, 0.9).add(cx + c * cr * 0.96, cy + s * cr * 0.96, 0.9).add(cx + c * cr * 0.8, cy + s * cr * 0.8, 0.25); };
  for (const [a, b] of [[-0.2, 0], [0, 0.25], [0.25, 0.5]]) {
    for (let k = 1; k < 5; k++) { const q = lerp(a, b, k / 5) * TAU; line.add(cx + Math.cos(q) * cr * 0.99, cy + Math.sin(q) * cr * 0.99, 0.2); }
    tick(b * TAU);
  }
  line.mark("hands").add(cx - cr * 0.5, cy + 6, 0.12).add(cx, cy, 0.9);
  hand(-2.62, cr * 0.46, 1.25);
  hand(-TAU / 4 + (min / 60) * TAU, cr * 0.74, 0.95);
  tick(-TAU / 4 + 0.001);
  line.add(cx - cr * 0.3, cy - cr * 0.3, 0.1).add(cx - cr * 0.75, cy + cr * 0.62, 0.1);
  /* and drops to the ground, out of sight */
  line.mark("drop").add(cx - cr * 0.98, cy + cr * 0.4, 0.4).add(cx - cr * 1.9, cy + cr * 1.8, 0.8).add(cx - 620, -260, 0.9).add(cx - 780, -30).add(cx - 640, 2).add(Math.min(cx - 560, x - 200), 0);
  line.mark("you").add(x - 80 * s, 1);
  you(line, x, 0, pose, { f, s });
  const [tx, ty, tw] = table;
  line.mark("table").add(Math.max(x + 60 * s, lerp(x, tx, 0.6)), 2).add(tx + 14, 0, 1, true).add(tx + 26, ty * 0.5).add(tx + 24, ty + 8, 1, true).add(tx - 24, ty + 3, 1, true).add(tx - 26, ty - 2, 1, true);
  /* the name first, then round the back, the files, and the front over them */
  const X = tx + 60, Y = ty;
  line.mark("folder").add(X - 20, Y);
  line.add(X + 60, Y - 14, 0.1).add(X + 140, Y - 34, 0.08);
  const e = write(line, "work", X + 150, Y - 42, 1.6, { press: 0.8 });
  line.add(e + 20, Y - 30, 0.14).add(e + 40, Y - 6, 0.14).add(X + 210, Y + 1, 0.6).add(X, Y, 1, true);
  line.add(X - 10, Y - 80).add(X - 12, Y + LIP - 16, 1, true).add(X + 4, Y + LIP - 4, 0.6);
  for (let i = 0; i < 5; i++) {
    line.mark("file" + i);
    unravel(line, i, X, Y, clamp(pull[i] ?? 0), twang[i] ?? 0, i === 4 ? (o.lift ?? 0) : 0);
  }
  line.mark("front").add(X + 432, Y + LIP - 2, 1).add(X + 440, Y + LIP + 4, 1, true).add(X + 428, Y - 60).add(X + 420, Y - 2, 1, true).add(X + 210, Y + 3).add(X - 2, Y - 1, 1, true)
    .add(X - 12, Y - 70).add(X - 18, Y + LIP - 2, 1.1, true).add(X + 120, Y + LIP + 5).add(X + 300, Y + LIP - 1).add(X + 449, Y + LIP + 3, 1.1, true).add(X + 432, Y - 60, 0.9).add(X + 424, Y, 1);
  line.mark("edge").add(X + 470, Y + 1).add(tx + tw, Y - 1, 1, true).add(tx + tw + 3, Y + 9, 1, true).add(tx + tw - 44, Y + 10, 0.9, true).add(tx + tw - 40, Y * 0.5).add(tx + tw - 30, 0, 1, true).add(tx + tw + 40, 2);
  return line;
}

/** The busy scribble that eats your files: a hand that will not stop. */
export function tangle(line, cx, cy, n = 64, { w = 230, h = 200, seed = 5, via = [cx - w * 1.1, cy + h * 0.9] } = {}) {
  line.mark("tangle").add(...via, 0.8);
  for (let i = 0; i < n; i++) {
    const g = 0.3 + 0.7 * Math.min(1, i / 22);
    const a = i * 2.35 + noise(i, seed) * 1.3;
    const r = 0.55 + 0.45 * hash(i * 17 + seed);
    line.add(cx + Math.cos(a) * w * r * g, cy + Math.sin(a) * h * r * g, 0.75 + 0.75 * hash(i + seed * 99), i % 7 === 3);
  }
  return line;
}

/** Off the table and up to where it asks; then the thread over to you. */
export const ask = (line, x, y, word = "delete?", size = 2.5, via = [[x - 24, y + 60, 0.8], [x - 30, y + 14, 0.5]]) => {
  line.mark("ask");
  via.forEach((q) => line.add(...q));
  return write(line, word, x, y, size, { tilt: -0.05 });
};

/* ---------- 2. yes, yes, yes ---------- */

/** Lines, as in "write it out a hundred times". They get worse. */
export function lines(line, { x = 90, y = -900, w = 1740, rows = 5, gap = 125, size = 1.75, sag = 26 }) {
  let k = 0, yes = 0;
  const Y = (r, q) => y + r * gap + sag * (r / rows) * Math.sin(((q - x) / w) * Math.PI) + noise(q / 300, 4) * 5;
  for (let r = 0; r < rows; r++) {
    const lazy = clamp((r - rows * 0.42) / (rows * 0.55)) ** 0.9;
    const words = r >= rows * 0.55 ? ["yes "] : ["allow? ", "yes "];
    if (words.length === 1 || r === 0) k = 0;
    let px = x + noise(r, 5) * 12;
    line.mark("row" + r).add(px - 22, Y(r, px) + (r ? 14 : 0), 0.12);
    for (;;) {
      const word = words[k++ % words.length];
      if (px + measure(word.trim(), size) > x + w) { k--; break; }
      if (word === "yes ") line.mark("yes" + yes++);
      px = write(line, word, px, Y(r, px), size, { lazy: clamp(lazy + noise(k + r * 9, 3) * 0.06), press: word === "yes " ? 1.2 : 0.72 });
    }
    // Home again below the tails of this row and above the heads of the next.
    if (r < rows - 1) { const at = (q) => Y(r, q) + 40; line.mark("home" + r).add(px + 6, at(px) - 6, 0.12); for (let q = px - 60; q > x - 10; q -= 170) line.add(q, at(q), 0.1); line.add(x - 34, at(x) + 16, 0.12); }
  }
  return line;
}

/** A tick made by the line without stopping. */
export const tick = (line, x, y, s = 1) => line.add(x, y).add(x + 12 * s, y + 4 * s).add(x + 24 * s, y + 24 * s, 1.2, true).add(x + 58 * s, y - 34 * s, 1.1, true).add(x + 50 * s, y - 8 * s, 0.3).add(x + 66 * s, y, 0.9);

/* ---------- 3. mornings ---------- */

/** The horizon lifts, goes over, and comes down again: a sun. */
export function sunrise(line, x, r = 150, { up = 0.12, rays = 6, tired = 0, seed = 3 } = {}) {
  const cy = -r * up;
  const a0 = Math.PI - Math.asin(up), a1 = TAU + Math.asin(up);
  const on = (a, q, w, c = false) => line.add(x + Math.cos(a) * q, cy + Math.sin(a) * q, w, c);
  line.add(x - r - 60, 1).add(x + Math.cos(a0) * r, 1, 1, true);
  for (let i = 1; i < 12; i++) { const a = lerp(a0, a1, i / 12); on(a, r * (1 + 0.025 * Math.sin(4 * a + seed)), 1.05); }
  line.add(x + Math.cos(a1) * r * 1.02, 1, 1, true);
  // Back over the top for the rays, every one a flick, then on along the ground.
  for (let i = 0; i < rays; i++) {
    const a = lerp(a1 - 0.3, a0 + 0.35, i / (rays - 1)) + noise(i, seed) * 0.07;
    const len = (0.34 + 0.42 * hash(i * 5 + seed)) * r * (1 - tired * 0.5);
    on(a, r * 1.22, 0.08); on(a, r * 1.24, 1.1, true); on(a + 0.03, r * 1.24 + len, 0.9, true); on(a - 0.05, r * 1.16, 0.08);
  }
  on(a0 + 0.1, r * 1.1, 0.08);
  return line.add(x + Math.cos(a0) * r * 0.9, 3, 0.08).add(x, 5, 0.3).add(x + r + 6, 2, 0.5).add(x + r + 50, 1);
}

/** The cat, sitting, seen from behind, and not listening. */
export function cat(line, x, y, s = 1, { tail = 0, up = 0 } = {}) {
  const a = line.p.length;
  // `up`: chin in the air and mouth open, for the one thing it has to say.
  line.draw(up ? "-46,0 -62,-20 -60,-62 -46,-98 -48,-118 -62,-138 -78,-162! -52,-158 -34,-170 -26,-190! -14,-164 6,-156! -10,-146 8,-134! 2,-114 16,-96 34,-60 34,-18 22,0 -10,3 -44,1" : "-46,0 -62,-20 -60,-62 -40,-98 -34,-116 -40,-138 -42,-166! -24,-150 -4,-152 14,-167! 14,-138 8,-116 16,-96 34,-60 34,-18 22,0 -10,3 -44,1", x, y, { s });
  const b = line.p.length - 1;
  line.draw("-10,2,.3 24,1,.6", x, y, { s });
  line.solid(line.p.length - 1, [{ poly: [[a, b]], stroke: [[a, line.p.length - 1]] }]);
  return line.add(x + 60 * s, y - 2 * s).add(x + 88 * s, y - 14 * s).add(x + (92 + tail) * s, y - 44 * s).add(x + (78 + tail) * s, y - 58 * s, 1.1).add(x + (98 + tail) * s, y - 40 * s, 0.6).add(x + 96 * s, y - 8 * s).add(x + 120 * s, y + 1);
}

/* ---------- 3b. what you explain, drawn in the air ---------- */

/** Boxes and arrows, as on every whiteboard. `tired` shrinks and bends it. */
export function plan(line, x, y, w, h, tired = 0) {
  const p = (a, b, q = 1, c = false) => line.add(x + a * w + tired * noise(a * 3 + b, 5) * 26, y + b * h + tired * (a * a * h * 0.35 + noise(a * 4, 8) * 18), q * (1 - tired * 0.2), c);
  p(-0.06, 0.62, 0.5); p(0, 0.5, 0.9, true); p(0.01, 0.06, 1, true); p(0.27, 0.04, 1, true); p(0.28, 0.5, 1, true); p(0.0, 0.52, 1, true);
  p(0.28, 0.5, 0.6, true); p(0.29, 0.3, 0.9); p(0.42, 0.27, 1, true); p(0.38, 0.2, 1, true); p(0.43, 0.27, 1, true); p(0.38, 0.35, 1, true); p(0.44, 0.27, 0.5);
  if (tired > 0.5) { p(0.5, 0.3, 0.9); p(0.56, 0.12); p(0.66, 0.2); p(0.62, 0.42); p(0.5, 0.36); return p(0.72, 0.5, 0.8); }
  for (let i = 0; i <= 14; i++) { const a = Math.PI - (i / 14) * TAU * 1.25; p(0.565 + Math.cos(a) * 0.115, 0.27 + Math.sin(a) * 0.23); }
  p(0.565, 0.6, 1); p(0.56, 0.74, 1, true); p(0.53, 0.66, 1, true); p(0.56, 0.75, 1, true); p(0.6, 0.66, 1, true); p(0.56, 0.75, 0.5);
  p(0.36, 0.78, 1, true); p(0.36, 1.08, 1, true); p(0.8, 1.06, 1, true); p(0.79, 0.77, 1, true); p(0.36, 0.78, 1, true);
  p(0.79, 0.79, 0.5); p(0.9, 0.6, 0.9); p(0.9, 0.42, 1, true); p(0.86, 0.5, 1, true); p(0.9, 0.41, 1, true); p(0.95, 0.5, 1, true); p(0.9, 0.41, 0.4);
  for (let i = 0; i <= 10; i++) { const a = TAU / 4 + (i / 10) * TAU * 1.05; p(0.9 + Math.cos(a) * 0.075, 0.22 + Math.sin(a) * 0.17); }
  return p(1.03, 0.62, 0.7);
}
/** Everything after point `from` falls down and lies along the ground. */
export function drop(line, from, u) {
  if (u <= 0) return;
  const n = line.p.length - from;
  const a = line.p[from], b = line.p[line.p.length - 1];
  const x0 = a.x, y0 = a.y;
  for (let i = 0; i < n; i++) {
    const q = line.p[from + i], v = clamp(u * 1.7 - 0.7 * (i / n)) ** 2; // it goes from your hand first
    const bump = v >= 1 ? 0 : Math.sin(v * Math.PI) * 12 * noise(i, 3);
    q.x = lerp(q.x, lerp(x0, b.x, i / (n - 1)), v) ;
    q.y = lerp(q.y, noise(i, 21) * 1.5, v) + bump;
    q.c = q.c && v < 0.5;
    q.w = lerp(q.w, 1, v);
  }
}

/* ---------- 4. the road ---------- */

/**
 * A hill with a flag, and the way up to it, so lightly drawn that you could miss
 * it. `g` maps the drawing on to the format; `flag` waves.
 */
export const WAY = [[560, 75], [700, 66], [900, 40], [1080, -20], [1130, -84], [1060, -140], [900, -168], [838, -214], [900, -272], [1010, -300], [1050, -356], [1000, -420], [1000, -522]];
export function hill(line, g, flag = 0) {
  const p = (a, b, w = 1, c = false) => line.add(...g(a, b), w, c);
  p(420, 1); p(575, -2, 1); p(690, -60); p(800, -215); p(900, -420); p(985, -520); p(1000, -524, 1, true);
  const [X, Y] = g(1000, -524), f = (a, b, w = 1, c = false) => line.add(X + a, Y + b, w, c);
  const s = (k) => Math.sin(flag + k) * (flag ? 9 : 4);
  f(-3, -100); f(2, -204, 1.1, true); f(48, -226 + s(0)); f(96, -190 + s(1)); f(150, -206 + s(2), 1.1, true); f(143, -138 + s(2), 1, true); f(96, -126 + s(1)); f(48, -160 + s(0)); f(3, -140, 1, true); f(1, -70, 0.7); f(2, -2, 1, true);
  p(1080, -470); p(1180, -300); p(1285, -110); p(1390, -2, 1, true);
  p(1200, 3, 0.1); p(900, 4, 0.08); p(620, 6, 0.08);
  return line;
}

/* ---------- 5. the cable ---------- */

/** A socket plate. It hides the cable that runs behind it. */
export function socket(line, x, y, s = 1) {
  const a = line.p.length;
  line.draw("-60,30 -63,-20 -59,-72! -12,-79 55,-75! 61,-10 57,60! 0,65 -58,61! -61,20", x, y, { s });
  const b = line.p.length - 1;
  line.draw("-40,16,.08 -22,-10,.1 -19,-25,.5 -19,-24,1.6 -20,3,1.6 -14,12,.08 8,-6,.08 17,-26,.5 17,-25,1.6 18,2,1.6 30,20,.08 60,38,.6", x, y, { s });
  return line.solid(line.p.length - 1, [{ poly: [[a, b]], stroke: [[a, line.p.length - 1]] }]);
}
/** The plug, seen from the front, cable down. */
export function plug(line, x, y, s = 1, r = 0) {
  const a = line.p.length;
  line.draw("-33,-30! 33,-28! 34,6 20,28 1,33 -20,27 -34,4 -33,-31!", x, y, { s, r });
  const b = line.p.length - 1;
  line.draw("-20,-10,.1 -19,-8,1.3 -2,-7,1.3 18,-8,1.3 16,4,.1 2,24,.1 2,34,1 3,60", x, y, { s, r });
  return line.solid(line.p.length - 1, [{ poly: [[a, b]], stroke: [[a, line.p.length - 1]] }]);
}
/** A price on a string. */
export function tag(line, x, y, n, s = 1, r = 0) {
  if (s < 0.05) return line.add(x, y).add(x + 10, y + 1);
  const from = line.p.length;
  const w = 30 + n * 27;
  line.add(x, y).add(x + 4 * s, y + 34 * s, 0.7);
  line.draw(`0,40 ${-w / 2},62! ${-w / 2 - 3},130! 0,134 ${w / 2 + 2},131! ${w / 2},60! 4,38`, x, y, { s });
  line.add(x - (w / 2 - 12) * s, y + 80 * s, 0.08);
  write(line, "$".repeat(n), x - (w / 2 - 6) * s, y + 116 * s, s * 1.05);
  line.add(x + (w / 2 - 6) * s, y + 126 * s, 0.1).add(x + (w / 2 - 6) * s, y + 62 * s, 0.1).add(x + 8 * s, y + 36 * s, 0.4);
  // It swings from the cable.
  const co = Math.cos(r), si = Math.sin(r);
  for (let i = from; i < line.p.length; i++) { const q = line.p[i], a = q.x - x, b = q.y - y; q.x = x + a * co - b * si; q.y = y + a * si + b * co; }
  return line.add(x + 10, y + 2, 0.8);
}

/* ---------- 6. the mark ---------- */

export function mark(line, x, y, s = 1, { rings = true } = {}) {
  const P = (a, b, w, c) => line.add(x + (a - 50) * s, y + (b - 50) * s, w, c);
  const ring = (rx, ry, deg, w, from, turns) => {
    const d = (deg * Math.PI) / 180, n = 26;
    for (let i = 0; i <= n; i++) {
      const a = from + (i / n) * TAU * turns;
      const u = Math.cos(a) * rx * (1 + 0.012 * Math.sin(3 * a)), v = Math.sin(a) * ry;
      P(50 + u * Math.cos(d) - v * Math.sin(d), 50 + u * Math.sin(d) + v * Math.cos(d), w);
    }
  };
  if (rings) {
    ring(46, 46, 0, 0.6, TAU / 4 + 0.25, -1.06);
    ring(46, 27, 34, 0.5, 0.1, -1.02);
    ring(46.5, 16.5, -26, 0.8, -0.2, -1.42);
  }
  P(14, 40, 0.1);
  for (const [a, b] of [[24, 28], [50, 27.4], [76.6, 28], [76, 39.4], [61, 50], [45.4, 61], [60, 61.4], [76.4, 60.8], [76, 72.4], [50, 72], [23.4, 72.4], [24, 61], [39, 50], [54.4, 39], [40, 38.8], [23.6, 39.4], [24.2, 26.6]]) P(a, b, 1.05, ![50, 61, 60, 39, 40].includes(a));
  return line;
}
