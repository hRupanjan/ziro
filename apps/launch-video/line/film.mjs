// What the picture is at any time `t`. Nothing here remembers the last frame.
import { clamp, lerp } from "./ink.mjs";
import { DRAWINGS, LEAD, onGrid, SAY, STORY } from "./cues.mjs";
import { BUILD, EDGE } from "./stories.mjs";

const NAMES = Object.keys(BUILD);
const inOut = (u) => u * u * (3 - 2 * u);
const last = (a) => a[a.length - 1];
const pose3 = (keys, t) => {
  const i = Math.max(0, keys.findIndex((k, n) => n && t <= k[0]) - 1);
  const a = keys[i], b = keys[Math.min(keys.length - 1, i + 1)];
  if (t >= last(keys)[0]) return last(keys)[1];
  const u = b[0] === a[0] ? 1 : inOut(clamp((t - a[0]) / (b[0] - a[0])));
  const [p, q] = [a[1], b[1]];
  // A long pull or push moves on the screen, not on the paper: hold the point
  // both frames share, or it lurches.
  const z = Math.exp(lerp(Math.log(p.z), Math.log(q.z), u));
  const v = Math.abs(p.z - q.z) < 0.05 ? u : (1 / p.z - 1 / z) / (1 / p.z - 1 / q.z);
  return { x: lerp(p.x, q.x, v), y: lerp(p.y, q.y, v), z };
};

/** Lay the stories out on the sheet: three rows, and the pen goes home twice. */
function lay(tall) {
  const ROW = tall ? 1720 : 1170, W = tall ? 1080 : 1920, H = tall ? 1920 : 1080;
  const G = tall ? 480 : 340; // how far below the middle of the frame the ground is
  const right = tall ? 3140 : 5140;
  const at = {
    files: [0, 0], allow: tall ? [1640, 0] : [2560, 0],
    days: [0, ROW], road: [right - EDGE(tall), ROW],
    plug: [0, 2 * ROW], end: [tall ? 1560 : 2330, 2 * ROW],
  };
  const left = tall ? -590 : -700, top = tall ? -1720 : -1000;
  const bottom = 2 * ROW + (tall ? 1300 : 700);
  const sheet = { edge: [[left, top], [right * 0.5, top + 12], [right - 14, top - 10], [right, ROW * 0.6], [right + 6, ROW + 300], [right - 10, bottom], [left - 8, bottom + 10], [left - 4, ROW]], grain: [left - 900, top - 700] };
  const st = {};
  let pen = [0, 0], cam = null;
  for (const name of NAMES) {
    const s = BUILD[name](tall), [ox, oy] = at[name];
    const from = [pen[0] - ox, pen[1] - oy];
    // The ground of the row above, for the lines that go home under it.
    const floor = -ROW;
    const world = ([t, x, z, up = 0]) => [t, { x: ox + x, y: oy + up - G / z, z }];
    const painCam = s.painCam.map(world);
    if (cam) painCam.unshift([0, cam]);
    const ziroCam = s.ziroCam.map(world);
    ziroCam.unshift([0, STORY[name].pain ? pose3(painCam, STORY[name].back) : cam]);
    const cut = (f) => (t) => ({ marks: [], ...f(t, from, floor), at: [ox, oy] });
    st[name] = { ...s, name, at: [ox, oy], pain: cut(s.pain), ziro: cut(s.ziro), painCam, ziroCam };
    st[name].done = st[name].ziro(STORY[name].ziro);
    cam = last(ziroCam)[1];
    pen = [ox + st[name].done.line.end.x, oy + st[name].done.line.end.y];
    // Where it can be seen from.
    const xs = st[name].done.line.p.map((q) => ox + q.x), ys = st[name].done.line.p.map((q) => oy + q.y);
    st[name].box = [Math.min(...xs) - 60, Math.min(...ys) - 60, Math.max(...xs) + 60, Math.max(...ys) + 60];
  }
  return { st, sheet, W, H };
}
const laid = {};
export const layout = (tall) => (laid[tall ? 1 : 0] ??= lay(tall));

/** The camera in a rewind: a few seconds a second is too fast for a move between
 * two places, so it is spread over `glide` story seconds either side. */
const rewound = (keys, u, back, glide = 0) => {
  const w = Math.min(glide, u - back), near = Array.from({ length: 13 }, (_, i) => pose3(keys, u + ((i - 6) / 6) * w));
  return Object.fromEntries(["x", "y", "z"].map((m) => [m, near.reduce((q, r) => q + r[m], 0) / near.length]));
};

/** Which story, which telling, and how far in. In a rewind the clock runs back. */
export function when(t) {
  const name = NAMES.find((n) => t < STORY[n].to) ?? last(NAMES);
  const s = STORY[name];
  if (t < s.turn) return { name, tell: "pain", at: t - s.from };
  if (t < s.again) {
    const u = (t - s.turn) / s.rewind;
    return { name, tell: "pain", back: true, at: lerp(s.pain, s.back, (u + inOut(u)) / 2) };
  }
  return { name, tell: "ziro", at: t - s.again };
}

/** The way to a new story starts LEAD early: from there to `k` is one move. */
const early = (t, k) => (t < k ? Math.max(0, ((t + LEAD) / (k + LEAD)) * k) : t);

/** The camera from one story to the next: it steps back a little and goes with
 * the tip of the pen, so that the line is never out of sight. Along a row it only
 * goes sideways and never back; to a new row it goes all the way round. */
const STEPS = 90;
const travel = (a, b, tip, sheet, W) => {
  const far = Math.abs(a.y - b.y) > 700, raw = [];
  for (let n = 0, top = a.x; n <= STEPS; n++) {
    const v = n / STEPS, e = inOut(v), arc = inOut(clamp(v / 0.35)) * inOut(clamp((1 - v) / 0.35)), [tx, ty] = tip(n);
    const z = lerp(a.z, b.z, e) * (1 - (far ? 0.38 : 0.15) * arc), y = lerp(a.y, b.y, e);
    let x = lerp(lerp(a.x, b.x, e), far ? tx : clamp(tx, a.x, b.x), 0.8 * arc);
    if (!far) x = top = Math.max(top, x);
    const l = sheet.edge[0][0] + 60 + W / 2 / z, r = sheet.edge[3][0] - 60 - W / 2 / z; // the table is for the skid
    raw.push({ x: clamp(x, Math.min(l, a.x, b.x), Math.max(r, a.x, b.x)), y: far ? lerp(y, ty, 0.8 * arc) : y, z });
  }
  // A steady hand: every point is the mean of its neighbours, twice.
  const calm = (path) => path.map((_, n) => {
    const w = Math.min(n, STEPS - n, 9), near = path.slice(n - w, n + w + 1);
    return Object.fromEntries(["x", "y", "z"].map((m) => [m, near.reduce((q, r) => q + r[m], 0) / near.length]));
  });
  return calm(calm(raw));
};

/** Everything `paint` needs for time `time`. The one place where time becomes steps:
 * line, camera, captions, marker, rewinds and type all follow from `t`. */
export function film(time, tall = false) {
  const t = onGrid(time);
  const { st, sheet, W, H } = layout(tall);
  const w = when(t), s = st[w.name], S = STORY[w.name];
  const at = w.back ? w.at : Math.max(0, t - (w.tell === "pain" ? S.from : S.again)) + 1e-4;
  const enter = (q, u) => q[STORY[q.name].pain ? "pain" : "ziro"](early(u, q.there));
  const cams = (q) => (STORY[q.name].pain ? q.painCam : q.ziroCam);
  const view = (q, u) => {
    const c = cams(q), k = c[1][0], v = ((u + LEAD) / (k + LEAD)) * STEPS;
    if (v >= STEPS) return pose3(c, u);
    const way = (q.way ??= travel(c[0][1], c[1][1], (n) => { const { line, upto } = enter(q, (n / STEPS) * (k + LEAD) - LEAD), p = line.sample(), tip = p.find((r) => r.at >= upto) ?? last(p); return [q.at[0] + tip.x, q.at[1] + tip.y - 60]; }, sheet, W));
    const n = Math.max(0, Math.floor(v)), f = v - n, mid = (m) => lerp(way[n][m], way[n + 1][m], f);
    return { x: mid("x"), y: mid("y"), z: mid("z") };
  };
  const first = w.name !== NAMES[0] && !w.back && w.tell === (S.pain ? "pain" : "ziro");
  const shot = first ? enter(s, at) : s[w.tell](at);
  const next = w.tell === "ziro" && t > S.to - LEAD ? st[NAMES[NAMES.indexOf(w.name) + 1]] : null;
  const ahead = next && enter(next, t - S.to + 1e-4);
  const still = shot.still && !w.back && !ahead;
  const cam = ahead ? view(next, t - S.to) : first ? view(s, w.at) : w.back ? rewound(s.painCam, w.at, S.back, s.glide) : pose3(w.tell === "pain" ? s.painCam : s.ziroCam, w.at);
  const far = [W / 2 / cam.z + 20, H / 2 / cam.z + 20];
  const seen = NAMES.slice(0, NAMES.indexOf(w.name)).map((n) => st[n]).filter(({ box: b }) => b[0] < cam.x + far[0] && b[2] > cam.x - far[0] && b[1] < cam.y + far[1] && b[3] > cam.y - far[1]);
  const all = [...seen.map((q) => ({ ...q.done, upto: Infinity })), shot, ...(ahead ? [ahead] : [])];
  const say = SAY.find((q) => t >= q.from && t < q.to);
  // The boil: a new version with every drawing, none when it is still.
  const boil = still ? 0 : 1 + (Math.round(t * DRAWINGS) % 3);
  return {
    cam, sheet, boil, say: say?.say,
    marks: all.flatMap((q) => q.marks.map((m) => ({ ...m, at: q.at }))),
    lines: all.map((q) => ({ line: q.line, upto: q.upto, at: q.at, boil: q === shot || q === ahead ? boil : 0 })),
    type: s.type ?? [], typed: shot.typed ?? 0, still,
  };
}
