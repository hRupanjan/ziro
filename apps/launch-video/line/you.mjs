// You: one stroke that comes up out of the ground through one shoe, goes round
// a jumper, a head of curls and a pair of glasses, and leaves through the other
// shoe. A pose is a plain object; two poses can be mixed.
import { clamp, lerp, read } from "./ink.mjs";

export const STAND = {
  hip: [0, -132], // from the point on the ground
  lean: 0.03, // of the back, radians, forward is +
  bow: 0, // how round the back is
  head: [0, 0], // pushed from where the neck puts it
  nod: 0, // radians, + looks down
  look: [0.55, 0], // where the glasses sit on the head, and so where it faces
  eye: 1, // 0 shut, 1 open, 1.6 shock
  pupil: [0.3, 0.1],
  hair: 1, // 0 flat, 1 curls, 2 on end
  mouth: [0.15, 0, 0], // width, smile (-1..1), open (0..1)
  footA: [-26, 0], footB: [30, 0], // back and front foot
  handA: [-34, -150], handB: [44, -150], // far and near hand, from the ground point
  bendA: 1, bendB: 1, // which way the elbows go
  mug: 0, // 1 carries it, more tips it
  pour: 0, // length of the coffee falling
  steam: 0,
  point: 0, // the near hand has a finger out
  wide: 1,
};

export const mix = (a, b, u) => {
  const o = {};
  for (const k in STAND) {
    const p = a[k] ?? STAND[k], q = b[k] ?? STAND[k];
    o[k] = Array.isArray(p) ? p.map((v, i) => lerp(v, q[i], u)) : lerp(p, q, u);
  }
  return o;
};

/** Knee or elbow between two joints. */
const joint = ([ax, ay], [bx, by], a, b, side) => {
  const dx = bx - ax, dy = by - ay;
  const d = Math.max(1, Math.min(Math.hypot(dx, dy), (a + b) * 0.998));
  const h = Math.sqrt(Math.max(0, a * a - ((a * a - b * b + d * d) / (2 * d)) ** 2));
  const m = (a * a - b * b + d * d) / (2 * d) / d;
  return [ax + dx * m - (dy / d) * h * side, ay + dy * m + (dx / d) * h * side];
};

const R = 62;
/** Round the head: curls, glasses, mouth. In at the nape, out at the throat. */
function head(put, C, tilt, P) {
  const start = put.n();
  const on = (a, r) => [C[0] + Math.cos(a + tilt) * r, C[1] + Math.sin(a + tilt) * r * 1.02];
  const D = Math.PI / 180;
  put(...on(118 * D, R + 4), 0.9);
  put(...on(150 * D, R));
  put(...on(178 * D, R + 1));
  const curls = 6;
  for (let i = 0; i <= curls * 6; i++) {
    const u = i / (curls * 6);
    const a = lerp(196, 316, u) * D;
    const ph = u * curls * Math.PI * 2 - 0.6;
    const size = 12 + 4 * Math.sin(u * 9 + 1) + (P.hair > 1 ? 0 : 0);
    const h = P.hair;
    const r = R + 9 * h + Math.cos(ph) * size * (0.55 + 0.45 * h) + Math.max(0, h - 1) * (24 + 14 * Math.cos(ph)) * (0.5 + 0.5 * Math.sin(u * Math.PI));
    const q = on(a + Math.sin(ph) * 0.27 * (h > 1 ? 1 / h : 1), r);
    put(q[0], q[1] + (1 - Math.min(1, h)) * 10 * Math.abs(u - 0.5) * 2, 0.92);
  }
  put(...on(334 * D, R + 1));
  put(...on(352 * D, R + 1));
  const nose = P.look[0];
  put(...on((nose > 0 ? 8 : 6) * D, R + 9 * clamp(nose)), 1.05);
  put(...on(20 * D, R + 6 * clamp(nose)));
  put(...on(34 * D, R - 1));
  put(...on(66 * D, R + 1));
  put(...on(98 * D, R + 2));
  put(...on(122 * D, R + 1), 0.8);

  const faceAt = put.n() - 1;
  /* the face: glasses in one go, then the mouth */
  const face = (px, py) => { const co = Math.cos(tilt), si = Math.sin(tilt); return [C[0] + px * co - py * si, C[1] + px * si + py * co]; };
  const cx = P.look[0] * 27, cy = 0 + P.look[1] * 16;
  const r = 17, open = clamp(P.eye, 0.06, 1), big = 1 + Math.max(0, P.eye - 1) * 0.55;
  const gap = 23 * (1 - 0.18 * Math.abs(P.look[0])) * (1 + (big - 1) * 0.8);
  const lens = (ex, start, turns, dir) => {
    const n = 11;
    for (let i = 0; i <= n; i++) {
      const a = start + dir * turns * Math.PI * 2 * (i / n);
      put(...face(ex + Math.cos(a) * r * big * (1 + 0.04 * Math.sin(3 * a)), cy + Math.sin(a) * r * 1.06 * big * open + (1 - open) * 3), 0.78);
    }
  };
  const dot = (ex) => {
    const px = ex + P.pupil[0] * 7 * big, py = cy + P.pupil[1] * 7 * big * open + (1 - open) * 3;
    const k = open < 0.3 ? 0 : 1;
    for (let i = 0; i <= 5; i++) { const a = i * 1.4; put(...face(px + Math.cos(a) * 2.4, py + Math.sin(a) * 2.6), k ? 0.95 : 0.2); }
  };
  for (const a of [140, 160, 176]) put(...on(a * D, R + 1), 0.16);
  put(...face(-R * 0.86, cy - 1), 0.45);
  put(...face(cx - gap - r * big, cy - 1), 0.55);
  dot(cx - gap);
  put(...face(cx - gap + r, cy + 1), 0.15);
  lens(cx - gap, 0, 1.03, -1);
  put(...face(cx, cy - 4), 0.7);
  lens(cx + gap, Math.PI, 1.03, 1);
  put(...face(cx + gap - r + 4, cy + 2), 0.15);
  dot(cx + gap);
  const [mw, ms, mo] = P.mouth;
  const mx = cx * 1.05 + 1, my = cy + 35 - ms * 2;
  const W = 4 + 22 * mw;
  // Lift between two marks: thin at once, and thin until the next one.
  const hop = (x0, y0, x1, y1) => { put(...face(lerp(x0, x1, 0.12), lerp(y0, y1, 0.12)), 0.08); put(...face(lerp(x0, x1, 0.92), lerp(y0, y1, 0.92)), 0.08); };
  hop(cx + gap, cy, mo > 0.05 ? mx + W * 0.8 : mx + W, mo > 0.05 ? my : my - ms * 7);
  const lips = put.n();
  if (mo > 0.05) for (let i = 0; i <= 9; i++) { const a = -0.3 + (i / 9) * 6.6; put(...face(mx + Math.cos(a) * W * 0.8, my + 2 + Math.sin(a) * 16 * mo - ms * 4 * Math.cos(a) ** 2), 0.75); }
  else { put(...face(mx + W, my - ms * 7), 0.85); put(...face(mx, my + ms * 5), 0.85); put(...face(mx - W, my - ms * 7), 0.85); }
  const lipsEnd = put.n() - 1;
  put(...face(mo > 0.05 ? mx + W * 0.7 : mx - W + 1, my + 3), 0.08);
  put(...on(100 * D, R + 1), 0.08);
  put(...on(108 * D, R + 2), 0.3);
  const all = [start, put.n() - 1];
  return [{ poly: [[start, faceAt]], stroke: [all] }, ...(mo > 0.05 ? [{ poly: [[lips, lipsEnd]], fill: true }] : [])];
}

/** Collects a figure's points; `done` lays them on the line, solid shapes and all. */
const sheet = (line, x, y, s, f, turn) => {
  const pts = [];
  const put = (px, py, w = 1, c = false) => { pts.push({ x: px, y: py, w, c }); };
  put.n = () => pts.length;
  // Trousers are the pen leaning hard on the paper, whatever the size of you.
  put.leg = (23 * s) / line.width;
  put.done = (layers, at) => {
    const base = line.p.length, N = pts.length - 1;
    const map = ([a, b]) => (turn ? [base + N - b, base + N - a] : [base + a, base + b]);
    if (turn) pts.reverse();
    for (const q of pts) line.add(x + q.x * s * f, y + q.y * s, q.w, q.c);
    if (layers) line.solid(turn ? base + N : base + at, layers.map((l) => ({ ...l, poly: l.poly && (turn ? [...l.poly].reverse() : l.poly).map(map), halo: l.halo?.map(map), stroke: l.stroke?.map(map) })));
    return line;
  };
  return put;
};

/**
 * Down and out: knees under you, seat in the air, face on the floor, one arm
 * still going. In at the shoes, out of the hand (`back` goes the other way).
 */
export function flat(line, x, y, { s = 1, f = 1, back = false, eye = 0.28, mouth = [0.25, 0, 0.25], hand = 0, hair = 0.6 } = {}) {
  const put = sheet(line, x, y, s, f, back);
  const run = (d) => { const a = put.n(); for (const q of read(d)) put(q.x, q.y, q.w, q.c); return [a, put.n() - 1]; };
  const T = put.leg;
  const shoe = run("-70,0 -44,1 -34,-4,1.1 -30,-22 -20,-32,1.1 -8,-28 -2,-8,1.1 -16,0 -34,2 -8,-2,.6 2,-14");
  const l0 = put.n();
  put(8, -13, 1); put(10, -13, T); put(66, -11, T); put(122, -14, T * 1.05); put(122, -64, T); put(116, -112, T * 1.1);
  const leg = [l0 + 1, put.n() - 1];
  put(112, -128, 1);
  const back1 = run("100,-150 94,-128,1.1 92,-154! 128,-174,1.1 176,-164 220,-134 246,-108");
  const hood = run("238,-128 252,-146,1.1 278,-134 282,-108");
  const h = head(put, [330, -56], 0.34, { ...STAND, look: [0.75, 0.1], eye, pupil: [0.4, 0.5], hair, mouth });
  const front = run("276,-34,.9 250,-26 206,-46 160,-76 134,-96! 100,-152 112,-164,.9 146,-104 150,-90");
  run("~ 200,-60,.08 236,-40,.08");
  const a0 = put.n();
  run("= 252,-46 300,-14 372,-14"); put(416, -20 + hand * 0.5); put(422, 2 + hand * 0.2); put(414, -20 + hand * 0.5);
  put(434, -25 + hand); put(458, -20 + hand, 1.1); put(462, -6 + hand * 0.6); put(446, 1, 1.1); put(420, 2);
  run("370,5 292,6 246,-22");
  const arm = [a0, put.n() - 1];
  run("~ 300,-2,.08 440,0,.08"); put(466, -2 + hand * 0.5, 0.3);
  return put.done([{ poly: [shoe], stroke: [shoe] }, { stroke: [leg] }, { poly: [arm], stroke: [arm] }, { poly: [back1, hood, front], stroke: [back1, hood, front] }, ...h], put.n() - 1);
}

/**
 * Add the figure to the line. `f` is 1 facing right, -1 facing left; the line
 * always arrives at the left foot and leaves by the right one, or by the hand
 * (`hold`), which makes the line something you are holding.
 */
export function you(line, x, y, pose, { f = 1, s = 1, hold = false, back = false } = {}) {
  const P = { ...STAND, ...pose };
  const put = sheet(line, x, y, s, f, f < 0 !== back);
  const T = put.leg;
  const H = P.hip;
  const up = [Math.sin(P.lean), -Math.cos(P.lean)];
  const side = [Math.cos(P.lean), Math.sin(P.lean)];
  const TALL = 124;
  /** A place on the body: u from hip to neck, v across, plus the bow. */
  const body = (u, v) => {
    const b = -Math.sin(clamp(u) * Math.PI) * P.bow * 34 + u * u * P.bow * 40;
    return [H[0] + up[0] * TALL * u + side[0] * (v * P.wide + b), H[1] + up[1] * TALL * u + side[1] * (v * P.wide + b)];
  };
  const run = (list) => { const a = put.n(); for (const [u, v, w, c] of list) put(...body(u, v), w ?? 1, !!c); return [a, put.n() - 1]; };

  const shoe = ([fx, fy], first) => {
    // A foot that has left the ground behind you hangs from its toes.
    const tip = fx < H[0] ? clamp(-fy / 34) * 0.75 : 0;
    const co = Math.cos(tip), si = Math.sin(tip);
    const p = (a, b, w) => put(fx - 2 + (a + 2) * co - (b + 26) * si, fy - 26 + (a + 2) * si + (b + 26) * co, w);
    const a = put.n();
    // heel, sole, toe, over the laces to the ankle; the other one in reverse
    if (first) { if (tip < 0.1) p(-17, -1); p(6, 1, 1.15); p(33, -1, 1.1); p(37, -13); p(20, -21); p(9, -31); p(-12, -30); p(-16, -12); p(-15, -8, 0.6); p(8, -7, 0.6); p(35, -8, 0.6); p(12, -26, 0.15); }
    else { p(-12, -28); p(-16, -13); p(-15, -1, 1.1); p(6, 1, 1.15); p(33, -1, 1.1); p(37, -13); p(20, -21); p(9, -31); p(-10, -30); p(-15, -8, 0.6); p(8, -7, 0.6); p(35, -8, 0.6); p(36, 0, 0.7); }
    return [a, put.n() - 1];
  };
  const leg = (hip, foot, down) => {
    const an = [foot[0] - 2, foot[1] - 30];
    const kn = joint(hip, an, 52, 52, -1);
    const [a, b] = down ? [hip, an] : [an, hip];
    put(...a, 1);
    const n = put.n();
    put(a[0], a[1] - 1, T); put(...kn, T * 0.95); put(...b, T);
    const e = put.n() - 1;
    put(b[0], b[1] - 1, 1);
    return [n, e];
  };

  /* in through the back foot, up the leg and the back */
  const shoeA = shoe(P.footA, true);
  const legA = leg(body(-0.02, -15), P.footA, false);
  const back1 = run([[0.02, -20, 0.6], [0, -35, 1.1], [0.1, -36], [0.22, -43], [0.5, -42, 1.05], [0.78, -35]]);
  const shA = body(0.8, -24), shB = body(0.78, 3);
  const arm = (sh, hand, bend, tail) => {
    const start = put.n();
    const el = joint(sh, hand, 60, 56, bend);
    const ax = hand[0] - el[0], ay = hand[1] - el[1], d = Math.hypot(ax, ay) || 1;
    const u = [ax / d, ay / d], n = [-u[1] * bend, u[0] * bend];
    const e = (q, a, b, w) => put(q[0] + u[0] * a + n[0] * b, q[1] + u[1] * a + n[1] * b, w);
    const bx = el[0] - sh[0], by = el[1] - sh[1], bd = Math.hypot(bx, by) || 1, m = [(-by / bd) * bend, (bx / bd) * bend];
    put(sh[0] - m[0] * 11, sh[1] - m[1] * 11);
    put(el[0] - (n[0] + m[0]) * 6, el[1] - (n[1] + m[1]) * 6);
    e(hand, -11, -10); e(hand, -9, 10); e(hand, -10, -8, 0.8); // the cuff
    let extra = [];
    if (tail) extra = tail(hand, u, n) ?? [];
    else if (P.point && sh === shB) {
      const k = 14 + 26 * P.point;
      for (const [a, b, w] of [[6, -9, 1], [k, -6, 0.95], [k + 3, 0, 1.05], [10, 1, 0.95], [16, 7, 0.95], [8, 13, 1]]) e(hand, a, b, w);
    }
    else { e(hand, 9, -9); e(hand, 17, 0, 1.1); e(hand, 6, 11); }
    e(hand, -9, 10);
    put(el[0] + (n[0] + m[0]) * 6, el[1] + (n[1] + m[1]) * 6);
    put(sh[0] + m[0] * 13 + (bx / bd) * 14, sh[1] + m[1] * 13 + (by / bd) * 14, 0.9);
    const r = [start, put.n() - 1];
    return { layers: [{ poly: [r], stroke: [r] }, ...extra], el, u, n };
  };
  const far = P.handA ? arm(shA, P.handA, P.bendA).layers : [];
  if (P.handA) put(...body(0.8, -30), 0.3);
  const hood = run([[0.79, -34, 0.6], [0.88, -32, 0.9], [0.95, -47, 1.1], [1.1, -46], [1.17, -28], [1.12, -13]]);

  /* round the head */
  const N = body(1, 0);
  const C = [N[0] + up[0] * 70 + 7 + P.head[0], N[1] + up[1] * 70 + P.head[1]];
  const skull = head(put, C, P.nod + P.lean * 0.5, P);

  /* neck, hood, strings, down the front, and the band round the bottom */
  const front = run([[1.1, 11, 0.9], [1.0, 12], [0.94, 20, 1.05], [0.87, 19], [0.62, 21, 0.85], [0.87, 22, 0.6], [0.88, 29, 0.8], [0.68, 31, 0.85], [0.9, 30, 0.7], [0.76, 34], [0.5, 40, 1.05], [0.22, 42], [0.1, 35], [0, 34, 1.1, true], [-0.02, 0], [0, -35, 1.1, true], [0.1, -36, 0.8], [0.085, 0, 0.8], [0.1, 35, 0.8]]);
  const pocket = run([[0.14, 27, 0.15], [0.17, 31, 0.7], [0.4, 26, 0.8], [0.42, 2, 0.8], [0.17, -8, 0.7], [0.3, -6, 0.08], [0.7, 8, 0.08]]);
  const mug = P.mug ? (h) => {
    const a = Math.min(1.75, P.mug - 1) * 1.0;
    const g = (px, py) => [h[0] + 6 + px * Math.cos(a) - py * Math.sin(a), h[1] - 4 + px * Math.sin(a) + py * Math.cos(a)];
    const m = (px, py, w = 1, c = false) => put(...g(px, py), w, c);
    m(-6, 12); m(-8, -10, 0.95); m(4, -15, 0.95); m(16, -10); // fingers through the handle
    m(17, -21, 1, true);
    if (P.pour > 0) {
      m(34, -25); const lip = g(52, -22);
      put(lip[0], lip[1]); put(lip[0] + 12, lip[1] + 8); put(lip[0] + 17, lip[1] + 40 + P.pour * 0.3, 1.5);
      put(lip[0] + 18, lip[1] + P.pour, 2); put(lip[0] + 11, lip[1] + P.pour * 0.5, 1); put(lip[0] + 1, lip[1] + 14); m(34, -14, 0.7);
    } else {
      m(34, -25);
      if (P.steam) { const st = P.steam; m(38, -36, 0.35); for (let i = 1; i <= 6; i++) m(36 + Math.sin(i * 1.5 + st) * 7, -36 - i * 9, 0.5); for (let i = 6; i >= 1; i--) m(38 + Math.sin(i * 1.5 + st) * 7, -36 - i * 9, 0.4); m(38, -32, 0.3); }
      m(53, -21); m(34, -15, 0.75);
    }
    const c0 = put.n();
    m(17, -21, 0.9, true); m(19, 17); m(30, 23, 1.1); m(48, 18); m(53, -21, 1, true); m(35, -25); m(17, -20, 0.8);
    const cup = [c0, put.n() - 1];
    m(20, 18, 0.2);
    return [{ poly: [cup], stroke: [cup] }];
  } : null;
  const near = () => (P.handB ? arm(shB, P.handB, P.bendB, mug) : { layers: [] });
  let a1 = hold ? null : near();
  put(...body(0.2, 14), 0.08);
  const legB = leg(body(-0.02, 16), P.footB, true);
  const shoeB = shoe(P.footB, false);
  if (hold) {
    // The line goes back up inside you, down the sleeve and out of the hand.
    put(P.footB[0] - 2, P.footB[1] - 28, 0.08); put(...body(0.1, 14), 0.08); put(...body(0.7, 10), 0.08);
    a1 = near();
    put(a1.el[0], a1.el[1], 0.08);
    const e = (a, b, w) => put(P.handB[0] + a1.u[0] * a + a1.n[0] * b, P.handB[1] + a1.u[1] * a + a1.n[1] * b, w);
    e(-4, 0, 0.08); e(4, -2, 0.5);
  }
  const at = put.n() - 1;
  if (hold) { const [h, u] = [P.handB, a1.u]; put(h[0] + u[0] * 16, h[1] + u[1] * 16, 1); }
  return put.done([
    ...far, { poly: [shoeA], stroke: [shoeA] }, { stroke: [legA] }, { poly: [shoeB], halo: [legB], stroke: [legB, shoeB] },
    { poly: [back1, hood, front], stroke: [back1, hood, front, pocket] },
    ...skull, ...a1.layers,
  ], at);
}
