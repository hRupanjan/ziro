// Pen, marker and paper. A drawing is ONE centre line (`Line`), inked as a
// filled outline whose width is the pressure of the hand. The code runs in the
// browser and in Node, and everything is a function of its arguments: the hand
// wobble and the boil come from hashes, never from a clock or Math.random.

export const INK = "#1c1a19";
export const PAPER = "#f0eadc";
export const GREEN = "#c4f03c";
export const TABLE = "#b59f80";

export const lerp = (a, b, u) => a + (b - a) * u;
export const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
export const hash = (n) => {
  let x = Math.imul((n | 0) ^ 0x5bd1e995, 0x9e3779b1);
  x = Math.imul(x ^ (x >>> 15), 0x85ebca6b);
  return ((x ^ (x >>> 13)) >>> 0) / 4294967296;
};
/** Smooth noise, -1..1. */
export const noise = (x, seed = 0) => {
  const i = Math.floor(x);
  const f = x - i;
  const at = (k) => hash(k * 7919 + seed * 104729) * 2 - 1;
  return lerp(at(i), at(i + 1), f * f * (3 - 2 * f));
};

/**
 * Drawing shorthand. "x,y x,y,p x,y! ~ x,y = x,y": points in order, `,p` is
 * pressure for that point, `!` a corner, `~` lifts to a hairline (the pen
 * travels but never leaves the paper), `=` presses again.
 */
const parsed = new Map();
export const read = (d) => {
  if (parsed.has(d)) return parsed.get(d);
  let w = 1;
  const pts = [];
  for (const tok of d.trim().split(/\s+/)) {
    if (tok === "~") w = 0.2;
    else if (tok === "=") w = 1;
    else {
      const [x, y, p] = tok.replace("!", "").split(",").map(Number);
      pts.push({ x, y, w: p ?? w, c: tok.endsWith("!") });
    }
  }
  parsed.set(d, pts);
  return pts;
};

const STEP = 5; // world units between samples

/** Pressure between two points. Lifting to a hairline is quick, like a wrist. */
const press = (a, b, u, len) => {
  if (a > 0.45 && b < 0.3) return lerp(a, b, Math.min(1, (u * len) / 11));
  if (a < 0.3 && b > 0.45) return lerp(b, a, Math.min(1, ((1 - u) * len) / 11));
  return lerp(a, b, u);
};

/** Centripetal Catmull-Rom through the points, breaking at corners. */
const spline = (p, idx) => {
  const out = [];
  for (let i = 0; i < p.length - 1; i++) {
    idx.push(out.length);
    const b = p[i], c = p[i + 1];
    const a = b.c || i === 0 ? b : p[i - 1];
    const d = c.c || i + 2 >= p.length ? c : p[i + 2];
    const len = Math.hypot(c.x - b.x, c.y - b.y);
    const n = Math.max(1, Math.ceil(len / STEP));
    const t = (m, q) => Math.max(1e-3, Math.sqrt(Math.hypot(q.x - m.x, q.y - m.y)));
    const t0 = a === b ? t(b, c) : t(a, b), t1 = t(b, c), t2 = d === c ? t(b, c) : t(c, d);
    const tan = (k) => {
      const v0 = a === b ? c[k] - b[k] : t1 * ((b[k] - a[k]) / t0 - (c[k] - a[k]) / (t0 + t1) + (c[k] - b[k]) / t1);
      const v1 = d === c ? c[k] - b[k] : t1 * ((c[k] - b[k]) / t1 - (d[k] - b[k]) / (t1 + t2) + (d[k] - c[k]) / t2);
      return [v0, v1];
    };
    const [x0, x1] = tan("x"), [y0, y1] = tan("y");
    for (let j = 0; j < n; j++) {
      const u = j / n, u2 = u * u, u3 = u2 * u;
      const h1 = 2 * u3 - 3 * u2 + 1, h2 = u3 - 2 * u2 + u, h3 = -2 * u3 + 3 * u2, h4 = u3 - u2;
      out.push({ x: h1 * b.x + h2 * x0 + h3 * c.x + h4 * x1, y: h1 * b.y + h2 * y0 + h3 * c.y + h4 * y1, w: press(b.w, c.w, u, len), k: b.k, ink: lerp(b.ink ?? 1, c.ink ?? 1, u), hot: b.c && j === 0 });
    }
  }
  const e = p[p.length - 1];
  idx.push(out.length);
  out.push({ x: e.x, y: e.y, w: e.w, k: e.k, ink: e.ink ?? 1 });
  return out;
};

export class Line {
  constructor(width = 7) {
    this.p = [];
    this.width = width;
    this.piece = 0;
    this.names = {};
    this.solids = []; // shapes that hide what is behind them, once they are closed
    this.press = 1; // multiplies pressure from here on
    this.wet = 1; // 1 is a full pen, 0 a dry one
  }
  /** Name the place the pen has reached. Hand wobble is anchored to it. */
  mark(name) {
    this.piece++;
    this.names[name] = this.p.length;
    return this;
  }
  add(x, y, w = 1, c = false) {
    this.p.push({ x, y, w: w * this.press, c, k: this.piece, ink: this.wet });
    return this;
  }
  /** Draw shorthand, placed: scale, rotate (radians), mirror, move. */
  draw(d, x = 0, y = 0, { s = 1, sx = s, sy = s, r = 0, press = 1 } = {}) {
    const co = Math.cos(r), si = Math.sin(r);
    for (const q of typeof d === "string" ? read(d) : d) {
      const a = q.x * sx, b = q.y * sy;
      this.add(x + a * co - b * si, y + a * si + b * co, q.w * press, q.c);
    }
    return this;
  }
  get end() { return this.p[this.p.length - 1]; }
  /** The sampled line, with its running length. */
  sample() {
    if (this.s) return this.s;
    const s = spline(this.p, (this.idx = []));
    let run = 0, local = 0;
    for (let i = 0; i < s.length; i++) {
      const d = i ? Math.hypot(s[i].x - s[i - 1].x, s[i].y - s[i - 1].y) : 0;
      run += d;
      local = i && s[i].k !== s[i - 1].k ? 0 : local + d;
      s[i].at = run;
      s[i].l = local;
    }
    // How far each point is from the nearer end of its piece: the hand's drift
    // fades out there, so pieces meet.
    for (let i = s.length - 1, end = 0; i >= 0; i--) {
      if (i === s.length - 1 || s[i].k !== s[i + 1].k) end = s[i].l;
      s[i].e = Math.min(1, s[i].l / 45, (end - s[i].l) / 45);
    }
    this.length = run;
    return (this.s = s);
  }
  /**
   * From point `done` on, repaint these layers in order. Each has ranges of
   * points: `poly` is filled with paper (or ink), `halo` gets a paper edge, and
   * `stroke` is inked again on top.
   */
  solid(done, layers) { this.solids.push({ done, layers }); return this; }
  /** Length of the line where the named piece begins. */
  lengthAt(name) {
    const target = this.names[name];
    const s = this.sample();
    const k = this.p[Math.min(target, this.p.length - 1)].k;
    return s.find((q) => q.k === k)?.at ?? this.length;
  }
}

/** Ink the line up to `upto`. `boil` picks one of the redrawn versions. */
export function ink(ctx, line, { upto = Infinity, from = 0, boil = 0, shake = 1, color = INK, zoom = 1, tip = true, paper = PAPER } = {}) {
  const s = line.sample();
  const L = [], R = [], M = [];
  let first = 0;
  const amp = 1.5 * shake;
  for (let i = 0; i < s.length; i++) {
    const q = s[i];
    if (q.at > upto) break;
    const a = s[Math.max(0, i - 1)], b = s[Math.min(s.length - 1, i + 1)];
    const dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1;
    // The hand: a slow drift that belongs to the drawing, and a little that is
    // redrawn every time.
    const seed = q.k * 31;
    const x = q.x + (noise(q.l / 110, seed) * 2.6 + noise(q.l / 55, seed + 7 + boil * 53) * amp) * q.e;
    const y = q.y + (noise(q.l / 110, seed + 3) * 2.6 + noise(q.l / 55, seed + 11 + boil * 53) * amp) * q.e;
    // The pen slows down in a bend, and slow ink is wide ink.
    const z = s[Math.min(s.length - 1, i + 2)], o = s[Math.max(0, i - 2)];
    const turn = Math.abs(Math.atan2((q.x - o.x) * (z.y - q.y) - (q.y - o.y) * (z.x - q.x), (q.x - o.x) * (z.x - q.x) + (q.y - o.y) * (z.y - q.y)));
    let w = line.width * q.w * (0.8 + 0.3 * noise(q.l / 85, seed + 19) + (q.w > 1.7 ? 0 : q.hot ? 0.18 : 0.42) * clamp(turn / 1.2));
    if (upto < s[s.length - 1].at) w *= clamp(0.45 + (upto - q.at) / 26);
    w = Math.max(w, (q.w < 0.14 ? 0.7 : 1.1) / zoom);
    if (q.at < from) first = i + 1;
    M.push({ x, y, w, ink: q.ink, l: q.at, hot: q.hot });
    L.push([x - (dy / d) * w * 0.5, y + (dx / d) * w * 0.5]);
    R.push([x + (dy / d) * w * 0.5, y - (dx / d) * w * 0.5]);
  }
  const CH = 24;
  const stroke = (i0, i1) => {
    ctx.fillStyle = color;
    for (let i = i0; i < i1; i += CH) {
      const e = Math.min(i1, i + CH);
      if (M[i].ink < 0.995 || M[e].ink < 0.995) { bristles(ctx, M, i, e, color); continue; }
      ctx.beginPath();
      ctx.moveTo(...L[i]);
      for (let j = i + 1; j <= e; j++) ctx.lineTo(...L[j]);
      for (let j = e; j >= i; j--) ctx.lineTo(...R[j]);
      ctx.closePath();
      ctx.fill();
      ctx.beginPath();
      for (let j = i; j <= e; j++) {
        const m = M[j];
        // Round joins where the outline would fold over itself.
        if (m.w > 2.2 / zoom && (j === i || j === e || m.hot || j % 2 === 0)) { ctx.moveTo(m.x + m.w / 2, m.y); ctx.arc(m.x, m.y, m.w * 0.495, 0, 6.2832); }
      }
      ctx.fill();
    }
  };
  let done = first;
  const end = M.length - 1;
  for (const { done: d, layers } of [...line.solids].sort((a, b) => a.done - b.done)) {
    const to = line.idx[d];
    if (to > end) break;
    if (to <= first) continue;
    stroke(done, to);
    done = to;
    const at = (q) => Math.max(first, line.idx[q]);
    for (const { poly, fill, halo = [], stroke: again = [] } of layers) {
      if (poly) {
        ctx.beginPath();
        for (const [a, b] of poly) for (let j = at(a); j <= at(b); j++) ctx.lineTo(M[j].x, M[j].y);
        ctx.closePath();
        ctx.fillStyle = fill ? color : paper;
        ctx.globalAlpha = fill ? M[at(poly[0][0])].ink ** 2 : 1;
        ctx.fill();
        ctx.globalAlpha = 1;
      }
      for (const [a, b] of halo) {
        ctx.fillStyle = paper;
        ctx.beginPath();
        for (let j = at(a); j <= at(b); j++) { const m = M[j]; ctx.moveTo(m.x + m.w / 2 + line.width * 0.55, m.y); ctx.arc(m.x, m.y, m.w / 2 + line.width * 0.55, 0, 6.2832); }
        ctx.fill();
      }
      for (const [a, b] of again) stroke(at(a), at(b));
    }
  }
  stroke(done, end);
  const last = M[M.length - 1];
  if (tip && last && upto < s[s.length - 1].at) {
    ctx.beginPath(); // the wet point of the pen
    ctx.arc(last.x, last.y, line.width * 0.42, 0, 6.2832);
    ctx.fill();
  }
  return last;
}

/** A pen running dry: the stroke comes apart into the hairs that still hold ink. */
function bristles(ctx, M, i, e, color) {
  const n = 9;
  ctx.strokeStyle = color;
  ctx.lineCap = "round";
  for (let b = 0; b < n; b++) {
    const off = (b + 0.5) / n - 0.5;
    ctx.lineWidth = Math.max(0.8, (M[i].w / n) * 1.5);
    ctx.beginPath();
    let on = false;
    for (let j = i; j <= e; j++) {
      const m = M[j], nx = M[Math.min(M.length - 1, j + 1)], pv = M[Math.max(0, j - 1)];
      const dx = nx.x - pv.x, dy = nx.y - pv.y, d = Math.hypot(dx, dy) || 1;
      const grip = noise(m.l / 120, 400 + b * 3) * 0.32 + noise(m.l / 26, 600 + b) * 0.2 + 0.5;
      const holds = grip < m.ink * 1.25 - 0.06;
      const x = m.x - (dy / d) * off * m.w, y = m.y + (dx / d) * off * m.w;
      if (holds && on) ctx.lineTo(x, y);
      else if (holds) ctx.moveTo(x, y);
      on = holds;
    }
    ctx.stroke();
  }
}

/**
 * The marker: a flat nib held at one angle, so the stroke is thick or thin by
 * direction. Under the ink. `u` is how much of it has been laid down.
 */
export function marker(ctx, d, { x = 0, y = 0, s = 1, u = 1, nib = 40, angle = -1.15, boil = 0, color = GREEN } = {}) {
  if (u <= 0) return;
  const l = d instanceof Line ? d : new Line();
  if (l !== d) l.draw(d, x, y, { s });
  const all = l.sample();
  const p = all.filter((q) => q.at <= l.length * u + 0.01);
  if (p.length < 2) return;
  const nx = Math.cos(angle) * nib * 0.5, ny = Math.sin(angle) * nib * 0.5;
  const at = (q, i, k) => {
    const j = noise(q.at / 60, 900 + boil) * 1.3 + noise(q.at / 160, 77) * 3;
    return [q.x + nx * k + j * 0.4, q.y + ny * k + j];
  };
  ctx.save();
  ctx.fillStyle = color;
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.5;
  ctx.lineJoin = "round";
  for (let i = 0; i < p.length - 1; i++) {
    ctx.beginPath();
    for (const q of [at(p[i], i, 1), at(p[i + 1], i + 1, 1), at(p[i + 1], i + 1, -1), at(p[i], i, -1)]) ctx.lineTo(...q);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  }
  // Wet edges, and the streaks a worn felt tip leaves.
  ctx.lineCap = "butt";
  for (const [k, w, c] of [[0.93, 2.6, "#a9d420"], [-0.94, 2.2, "#a9d420"], [0.35, 1.6, "#d3f569"], [-0.2, 2.4, "#d3f569"], [-0.62, 1.2, "#b4df2b"]]) {
    ctx.strokeStyle = c;
    ctx.globalAlpha = 0.55;
    ctx.lineWidth = w;
    ctx.beginPath();
    let on = false;
    p.forEach((q, i) => {
      const gap = Math.abs(k) < 0.9 && noise(q.at / 70, 40 + k * 10) < -0.1;
      const [X, Y] = at(q, i, k);
      if (gap) on = false;
      else { on ? ctx.lineTo(X, Y) : ctx.moveTo(X, Y); on = true; }
    });
    ctx.stroke();
  }
  ctx.restore();
}

/** One tile of paper: tooth and a few fibres. It moves with the drawing. */
export function paperTile(makeCanvas, size = 512) {
  const c = makeCanvas(size, size);
  const g = c.getContext("2d");
  g.fillStyle = PAPER;
  g.fillRect(0, 0, size, size);
  const img = g.getImageData(0, 0, size, size);
  for (let i = 0; i < size * size; i++) {
    const v = (hash(i) - 0.5) * 7 + (hash((i >> 1) + 9e6) - 0.5) * 4;
    for (let k = 0; k < 3; k++) img.data[i * 4 + k] += v;
  }
  g.putImageData(img, 0, 0);
  g.lineWidth = 0.7;
  for (let i = 0; i < 70; i++) {
    const x = hash(i * 3 + 1e6) * size, y = hash(i * 3 + 2e6) * size, a = hash(i * 3 + 3e6) * 6.28, r = 8 + hash(i + 4e6) * 16;
    g.strokeStyle = i % 3 ? "rgba(120,96,60,.13)" : "rgba(255,255,255,.4)";
    for (const [ox, oy] of [[0, 0], [size, 0], [-size, 0], [0, size], [0, -size]]) {
      g.beginPath();
      g.moveTo(x + ox, y + oy);
      g.quadraticCurveTo(x + ox + Math.cos(a) * r, y + oy + Math.sin(a) * r, x + ox + Math.cos(a + 0.9) * r * 1.7, y + oy + Math.sin(a + 0.9) * r * 1.7);
      g.stroke();
    }
  }
  return c;
}
