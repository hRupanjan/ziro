// The film, story by story. Each is a function of the format that returns where
// it sits on the sheet and two tellings, `pain(t)` and `ziro(t)`: what the line,
// the marker, you and the camera do at `t` seconds. Units are the pixels of the
// frame at zoom 1; the ground is y = 0 and up is negative.
import { Line, clamp, lerp } from "./ink.mjs";
import { measure, write } from "./hand.mjs";
import { flat, mix, you } from "./you.mjs";
import * as S from "./scenes.mjs";
import { ALLOW, ALLOW2, DAYS, DAYS2, END, FILES, FILES2, lasts, loud, PLUG, PLUG2, ROAD, ROAD2, spoken, STORY } from "./cues.mjs";

/* ---------- easing by thought: what is being moved decides ---------- */
const outHard = (u) => 1 - (1 - u) ** 3; // thrown
const inOut = (u) => u * u * (3 - 2 * u); // carried
const fall = (u) => u * u; // dropped
const seg = (t, a, b) => clamp((t - a) / (b - a));
const step = (t, from, list) => list[clamp(Math.floor((t - from) * 12), 0, list.length - 1)];

/** Where the pen is: keys are [time, the name of a place, how far past it]. */
const penAt = (line, keys, t) => {
  const at = ([, name, plus = 0]) => (name === "END" ? line.length : name === "START" ? 0 : line.lengthAt(name)) + plus;
  line.sample();
  if (t <= keys[0][0]) return at(keys[0]);
  for (let i = 0; i < keys.length - 1; i++) if (t < keys[i + 1][0]) return lerp(at(keys[i]), at(keys[i + 1]), (keys[i + 1][3] ?? ((u) => u))(seg(t, keys[i][0], keys[i + 1][0])));
  return at(keys[keys.length - 1]);
};

/** The marker under a word: from just before it to just past it. */
const under = (word, x, y, size, tilt = 0) => {
  const w = measure(word, size);
  const at = (u, k) => `${x + w * u},${y - 6.5 * size + w * u * tilt + k}`;
  return { d: `${at(-0.03, 2)} ${at(0.3, -3)} ${at(0.7, 1)} ${at(1.03, -4)}`, nib: 21 * size };
};
const path = (pts) => pts.map((q) => q.join(",")).join(" ");

/* ---------- you ---------- */

const CARRY = { lean: 0.02, mug: 1.02, handB: [74, -150], handA: [-52, -112], steam: 1, look: [0.6, 0], pupil: [0.4, 0], mouth: [0.35, 0.7, 0], eye: 0.95 };
const BYE = { ...CARRY, handA: [-104, -236], bendA: -1, lean: -0.08, look: [0.55, -0.05], pupil: [0.6, 0], eye: 0.8, mouth: [0.45, 1, 0] };
const SHOCK = { eye: 1.7, pupil: [0.1, 0.1], hair: 2, mouth: [0.3, 0, 0.9], look: [0.55, 0], lean: -0.1, mug: 2.1, handB: [82, -154], handA: [-74, -108], footA: [-30, 0], footB: [34, 0] };
const SIP = { eye: 0.42, pupil: [0.5, -0.1], mouth: [0.3, 0.6, 0], look: [0.62, -0.1], lean: -0.04, mug: 1.2, handB: [70, -222], handA: [-46, -116], steam: 1 };
const STAND = { lean: 0.03, mouth: [0.3, 0.5, 0], look: [0.6, 0], pupil: [0.5, 0], handA: [-44, -108], handB: [46, -112], eye: 1 };
const SQUASH = { ...CARRY, hip: [0, -106], lean: 0.14, bow: 0.35, nod: 0.12, eye: 0.12, hair: 0.45, mouth: [0.2, -0.3, 0], handB: [78, -128], handA: [-56, -84], look: [0.72, 0.1] };
const STUNNED = { ...SHOCK, mug: 1.1, handB: [84, -176], hip: [0, -176], footA: [-46, -46], footB: [46, -58], hair: 2.3, eye: 1.8, lean: -0.16 };

/** Walking: the legs hurry, the hand with the coffee does not. */
const STRIDE = 66;
const walking = (x, dir, s, run = 0) => {
  const st = STRIDE * (1 + run * 0.35);
  const ph = (x * dir) / (4 * st * s) * Math.PI * 2;
  const foot = (p) => [st * Math.cos(p), -Math.max(0, -Math.sin(p)) * (34 + run * 22)];
  const bob = Math.abs(Math.sin(ph)) * (10 + run * 10);
  const legs = { hip: [4, -124 - bob], footA: foot(ph + Math.PI), footB: foot(ph), hair: 1 + (0.12 + run * 0.35) * Math.sin(ph * 2) };
  if (run) return { ...STAND, ...legs, mouth: [0.24, -0.45, 0], lean: 0.24, bendA: -1, bendB: -1, handA: [-50 + 50 * Math.cos(ph), -196 + 30 * Math.sin(ph)], handB: [116 + 12 * Math.sin(ph), -158 - 26 * Math.cos(ph)], look: [0.8, 0], pupil: [0.9, 0.1], eye: 1.4 };
  return { ...CARRY, ...legs, lean: 0.12, handA: [-34 + 46 * Math.cos(ph), -110 - 8 * Math.abs(Math.cos(ph))], handB: [80, -158 - bob * 0.35], look: [0.75, 0], pupil: [0.6, 0], eye: 0.7 };
};

/** A mouth that opens as far as the voice is loud, on twos. */
const lips = (at, mouth = [0.3, 0, 0]) => {
  const v = loud(at);
  return v < 0.1 ? mouth : [0.26 + 0.12 * v, mouth[1] * 0.4, 0.22 + 0.78 * v];
};
const speak = (pose, at) => ({ ...pose, mouth: lips(at, pose.mouth), nod: (pose.nod ?? 0) - 0.05 * loud(at) });

const steam = (pose, t, still) => (pose.steam ? { ...pose, steam: still ? 2 : 1 + (t * 5) % 6.283 } : pose);

/* ---------- 1. five minutes ---------- */

function files(tall) {
  const HOME = tall ? 300 : 520, AWAY = tall ? -230 : -330, K = 1.42;
  const SET = tall
    ? { clock: [270, -1130], cr: 140, table: [620, -262, 500], top: -1700 }
    : { clock: [170, -700], cr: 135, table: [820, -262, 540], top: -975 };
  const ASK = tall ? [560, -930, 2.5, 145] : [1378, -574, 2.12, 128]; // and from line to line
  const VIA = tall ? [[1168, -330, 0.6], [1120, -590, 0.12], [900, -640, 0.12], [640, -700, 0.12]] : [[1407, -150, 0.8], [1371, -500, 0.5], [1365, -546, 0.4]];
  const [X, Y] = [SET.table[0] + 60, SET.table[1]];
  const at1 = STORY.files.from, at2 = STORY.files.again;
  const minutes = (t, at) => at.reduce((m, a) => m + (t < a ? 0 : t < a + 0.085 ? 1.5 : 1), 0); // with a cheap hand's little kick

  const act1 = (t) => {
    const p = FILES, T = at1 + t;
    if (t < p.wave) return { x: HOME, pose: speak(CARRY, T) };
    if (t < p.leave) return { x: HOME, pose: speak({ ...BYE, handA: [-104 + step(t, p.wave, [0, 10, -10, 9, -9, 8, -7, 0]), -236] }, T) };
    if (t < p.leave + 0.09) return { x: HOME - 14, pose: { ...CARRY, look: [0, 0], pupil: [-0.4, 0], lean: -0.05 } };
    if (t < p.gone) { const x = lerp(HOME - 20, AWAY, seg(t, p.leave + 0.09, p.gone)); return { x, f: -1, pose: walking(x, -1, K) }; }
    if (t < p.back) return { x: AWAY, f: -1, pose: walking(AWAY, -1, K) };
    if (t < p.stop) { const x = lerp(AWAY, HOME, seg(t, p.back, p.stop)); return { x, pose: walking(x, 1, K) }; }
    // Nothing moves. Then the eyes, then everything.
    const rest = { ...CARRY, look: [0.68, 0], eye: 0.8, pupil: [0.55, 0], mouth: [0.3, 0.5, 0] };
    if (t < p.see) return { x: HOME, pose: rest, still: true };
    if (t < p.take - 0.08) return { x: HOME, pose: { ...rest, eye: 1.05, pupil: [0.9, 0.35], mouth: [0.2, 0, 0] } };
    if (t < p.take) return { x: HOME, pose: SQUASH };
    if (t < p.take + 0.09) return { x: HOME - 8, pose: STUNNED };
    if (t < p.pour) return { x: HOME - 14, pose: { ...SHOCK, mug: lerp(1.2, 1.8, seg(t, p.take + 0.09, p.pour)) } };
    const spill = { ...SHOCK, pour: 106 * seg(t, p.pour, p.pour + 0.16) ** 1.6 };
    // And a look at us. Did you see that?
    const us = { ...spill, look: [0.05, 0], pupil: [0, 0.05], mouth: [0.5, -0.35, 0], eye: 1.35, hair: 1.8 };
    if (t < p.us) return { x: HOME - 14, pose: spill };
    if (t < p.where) return { x: HOME - 14, still: true, pose: us };
    // "Um, where did everything go?" is asked of the table, then of us again.
    const word = t - p.where;
    const pose = word < 0.75 ? us : word < 1.5 ? { ...us, look: [0.62, 0.08], pupil: [0.8, 0.5], eye: 1.15 } : { ...us, look: [0.2, 0], handA: [-112, -196], bendA: -1, eye: 1.1 };
    return { x: HOME - 14, pose: speak(pose, T) };
  };
  const act2 = (t) => {
    const z = FILES2, T = at2 + t;
    if (t < z.back) return { x: AWAY, pose: walking(AWAY, 1, K) };
    if (t < z.stop) { const x = lerp(AWAY, HOME, seg(t, z.back, z.stop)); return { x, pose: walking(x, 1, K) }; }
    const read = { ...CARRY, look: [0.7, -0.25], pupil: [0.8, -0.7], nod: -0.14, eye: 1, mouth: [0.25, 0, 0] };
    if (t < z.look) return { x: HOME, pose: { ...CARRY, eye: 0.8 } };
    if (t < z.ask + 1.75) return { x: HOME, pose: read };
    // The to-do list. He thinks about a life without it.
    const want = { ...CARRY, look: [0.72, 0], pupil: [0.9, 0.15], eye: 1.15, mouth: [0.2, 0, 0], lean: 0.1, handB: [78, -160] };
    if (t < z.sip) return { x: HOME, pose: want };
    const sip = { ...SIP, handB: [58, -236], mug: 1.42, nod: 0.02, eye: 0.5, look: [0.72, 0], pupil: [0.9, 0.1], mouth: [0.1, 0, 0] };
    if (t < z.sip + 0.09) return { x: HOME, pose: mix(want, sip, 0.6) };
    if (t < z.tempting - 0.08) return { x: HOME, still: t > z.sip + 0.17, pose: sip };
    // It gets closer. So does he.
    if (t < z.no - 0.04) { const u = inOut(seg(t, z.tempting - 0.08, z.no - 0.2)); return { x: HOME + 34 * u, pose: speak({ ...want, lean: 0.12 + 0.2 * u, bow: 0.3 * u, handB: [84 + 10 * u, -152 + 14 * u], look: [0.8, 0.05], pupil: [1, 0.1], eye: 0.75 + 0.7 * u, mouth: [0.4, 0.8, 0], head: [6 + 10 * u, 2], footB: [40 + 26 * u, 0] }, T) }; }
    const done = { ...SIP, handB: [72, -196], mug: 1.05 };
    const shake = Math.floor((t - z.no + 0.04) * 12);
    if (t < z.keep) return { x: HOME, pose: speak({ ...done, look: [[0.2, 0.9, 0.15, 0.85][shake % 4 | 0] ?? 0.4, -0.05], pupil: [0.3, 0], eye: 0.8 }, T) };
    return { x: HOME, pose: { ...done, look: [0.68, -0.05], eye: 0.7 }, still: t > z.keep + 0.5 };
  };
  const base = ({ pose, still, ...o }, t) => ({ s: K, ...SET, ...o, pose: steam(pose, t, still) });

  const pain = (t) => {
    const p = FILES, a = act1(t);
    const pull = [0, 0, 0, 0, 0], twang = [0, 0, 0, 0, 0];
    p.pull.forEach((from, k) => {
      const i = 4 - k; // the one nearest the pen goes first
      pull[i] = outHard(seg(t, from, from + 0.22));
      const since = t - from - 0.18;
      twang[i] = since > 0 && since < 0.7 ? 34 * Math.exp(-since * 6) * Math.cos(since * 38) : 0;
    });
    const still = a.still || (t > p.gone + 0.08 && t < p.twitch);
    const l = new Line(8.5);
    S.five(l, base({ ...a, still, min: minutes(t, p.pull), pull, twang }, t));
    if (tall) S.tangle(l.add(1172, -330, 0.9), 800, -960, 72, { w: 230, h: 220, via: [1110, -720] });
    else S.tangle(l, 1660, -350, 72, { w: 220, h: 230 });
    const rest = l.lengthAt("tangle");
    let upto;
    if (t < 2.15) upto = penAt(l, [...p.pen.slice(0, -1).map(([a0, n, plus]) => [a0, n, plus * 900]), [2.15, "tangle", 0]], t);
    else {
      const nerves = t > p.twitch && t < p.pull[0] - 0.05 ? [26, 4, 44, 0][Math.floor((t - p.twitch) * 12) % 4] : 0;
      // It runs in bursts: a file gives it line, and it spends it.
      let u = 0;
      p.pull.forEach((from, k) => { u += [0.12, 0.16, 0.2, 0.24, 0.28][k] * outHard(seg(t, from, from + 0.34)); });
      upto = lerp(rest + nerves, l.length, u);
    }
    return { line: l, upto: t > p.knot + 0.1 ? Infinity : upto, still };
  };

  const ziro = (t) => {
    const z = FILES2, a = act2(t);
    const still = (t > z.line + 0.24 && t < z.back) || a.still;
    // The to-do list is half way out before it asks; an answer drops it back.
    const lift = (62 * outHard(seg(t, z.mark, z.mark + 0.2)) + 40 * inOut(seg(t, z.sip + 0.2, z.no - 0.2))) * (1 - fall(seg(t, z.keep + 0.05, z.keep + 0.2))) + (t > z.keep + 0.2 && t < z.keep + 0.37 ? step(t, z.keep + 0.2, [12, 5]) : 0);
    const l = new Line(8.5);
    S.five(l, base({ ...a, still, min: minutes(t, z.ticks), lift }, t));
    const [ax, ay, k, gap] = ASK, by2 = ay + gap, w1 = measure("delete", k), w2 = measure("to-do list?", k);
    S.ask(l, ax, ay, "delete", k, VIA);
    l.add(ax + w1 + 14, ay - 10, 0.12).add(ax + w1, ay + 34, 0.1).add(ax + 20, ay + 40, 0.1).add(ax - 16, by2 - 20, 0.1);
    write(l, "to-do list?", ax, by2, k, { tilt: -0.05 });
    // "But no": the same pen goes back and crosses it out.
    l.mark("strike").add(ax + w2 + 14, by2 - 90, 0.12).add(ax + w1 + 60, ay - 40, 0.12).add(ax + w1 + 24, ay - 66, 1.7, true).add(ax + w1 * 0.5, ay - 34, 1.9).add(ax - 22, ay - 14, 1.8, true)
      .add(ax - 30, by2 - 60, 0.1).add(ax - 20, by2 - 22, 1.8, true).add(ax + w2 * 0.5, by2 - 44, 1.9).add(ax + w2 + 14, by2 - 78, 1.8, true).add(ax + w2 * 0.5, by2 - 28, 1.9).add(ax - 24, by2 - 6, 1.6);
    // It stays: a tick on the file, and on to the next story.
    const [cx, cy] = [X + 368, Y - 300];
    l.mark("tick").add(cx - 60, cy - 40, 0.12).add(cx - 46, cy - 6, 2.7, true).add(cx - 16, cy + 34, 2.9, true).add(cx + 56, cy - 74, 2.7, true).mark("ticked").add(cx + 74, cy - 40, 0.12);
    if (tall) l.add(1130, -640, 0.1).add(1176, -560, 0.1); else l.add(cx + 90, by2 + 40, 0.12).add(ax + 60, by2 + 58, 0.1).add(ax + w2 + 30, by2 + 30, 0.1);
    const rest = l.lengthAt("ask");
    let upto = rest + (t > z.twitch && t < z.mark ? step(t, z.twitch, [18, 34]) : 0);
    if (t >= z.write[0]) upto = lerp(rest, l.lengthAt("strike"), seg(t, ...z.write));
    if (t >= z.no) upto = lerp(l.lengthAt("strike"), l.lengthAt("tick"), seg(t, z.no, z.no + 0.5));
    if (t >= z.tick) upto = penAt(l, [[z.tick, "tick"], [z.tick + 0.25, "ticked"], [z.tick + 0.6, "ticked"], [z.tick + 0.8, "END"]], t);
    const by = Y - 128 - 158 - lift;
    return {
      line: l, upto: t > z.tick + 0.8 ? Infinity : upto, still,
      marks: [
        { d: `${X + 366},${by + 10} ${X + 374},${by + 90} ${X + 368},${Y - 134}`, nib: 112, angle: 0.06, u: seg(t, z.mark, z.mark + 0.18) },
        { ...under("delete", ax, ay, k, -0.05), u: seg(t, z.ask + 0.6, z.ask + 1.1) },
        { ...under("to-do list?", ax, by2, k, -0.05), u: seg(t, z.ask + 1.5, z.ask + 2.2) },
      ],
    };
  };
  const p = FILES, z = FILES2;
  const wide = tall ? [650, 1] : [900, 1];
  return {
    pain, ziro,
    painCam: tall
      ? [[0, 330, 1.9, -900], [0.42, 320, 1.75, -890], [1.25, 420, 1.25], [2.1, ...wide], [p.stop + 0.1, ...wide], [p.take - 0.06, ...wide], [p.take + 0.12, 470, 1.22], [99, 470, 1.22]]
      : [[0, 230, 2.2, -560], [0.42, 215, 2.05, -545], [1.25, 480, 1.36], [2.1, ...wide], [p.twitch - 0.05, ...wide], [p.pull[4] - 0.27, 1000, 1], [p.knot - 0.1, 1000, 1], [p.stop, 850, 1.04], [p.take - 0.06, 850, 1.04], [p.take + 0.12, 720, 1.26], [99, 720, 1.26]],
    ziroCam: tall
      ? [[0.3, ...wide], [1.3, 668, 1.07], [99, 668, 1.07]]
      : [[0.3, 900, 1], [1.3, 1108, 1.2], [99, 1108, 1.2]] // close to you, who is being asked,
  };
}

/* ---------- 2. yes, yes, yes ---------- */

function allow(tall) {
  const HX = tall ? 270 : 205, K = tall ? 1.6 : 1.45;
  const PAGE = tall ? { x: 76, y: -1278, w: 950, rows: 6, gap: 119, size: 1.72, sag: 18 } : { x: 478, y: -762, w: 1330, rows: 5, gap: 118, size: 1.72, sag: 14 };
  const FX = tall ? 210 : 70, FK = 1.3;
  const SIGN = tall ? [770, -640, 268] : [1470, -560, 290];
  const at1 = STORY.allow.from, at2 = STORY.allow.again;

  const arrive = (l, from) => { const [x, y] = from; return l.add(x, y, 1.2).add(x + 40, y + 30, 0.9).add(x + 100, y * 0.45, 0.9).add(Math.min(-180, x + 230), -14).add(-120, 1).mark("you"); };
  /** From your shoe to the top of the page, round the outside of the writing. */
  const climb = (l, x) => (tall
    ? l.add(x + 160, 0, 0.8).add(1000, -30, 0.5).add(1062, -200, 0.12).add(1064, -1000, 0.1).add(1050, -1400, 0.1).add(900, -1450, 0.1).add(200, -1450, 0.1).add(40, -1410, 0.1)
    : l.add(x + 130, -6, 0.6).add(432, -90, 0.12).add(424, -400, 0.1).add(430, -740, 0.1));
  // Every yes costs you something. Halfway he tries shouting at it.
  const JAB = { ...STAND, eye: 1.25, lean: 0.2, hair: 1.4, mouth: [0.3, -0.3, 0], look: [0.72, -0.15], pupil: [0.9, -0.5], handB: [116, -206], bendB: -1, point: 1, handA: [-84, -128], bendA: -1 };
  const WEAR = [
    { ...STAND, eye: 1, mouth: [0.35, 0.8, 0], look: [0.7, -0.2], pupil: [0.6, -0.6] },
    { ...STAND, eye: 0.8, mouth: [0.3, 0.2, 0], look: [0.7, -0.15], pupil: [0.6, -0.4] },
    { ...STAND, eye: 0.62, lean: 0.12, bow: 0.2, mouth: [0.3, -0.2, 0], look: [0.7, -0.05], hair: 0.85, handB: [60, -100] },
    { ...STAND, eye: 0.45, lean: 0.24, bow: 0.4, mouth: [0.3, -0.4, 0], look: [0.68, 0.1], hair: 0.7, handB: [72, -92], handA: [-10, -80] },
    JAB,
    { ...JAB, eye: 1.4, lean: 0.3, hair: 1.7, handB: [132, -188], handA: [-96, -150] },
    { ...JAB, eye: 1.55, lean: 0.12, hair: 2, handB: [104, -262], handA: [-104, -196], look: [0.6, -0.25], point: 0 },
  ];
  // The sigh takes the last of it out.
  const EMPTY = { ...STAND, eye: 0.14, lean: 0.5, bow: 0.8, nod: 0.2, mouth: [0.3, -0.5, 0], look: [0.65, 0.3], hair: 0.45, hip: [-14, -112], handB: [104, -44], handA: [60, -40] };
  const TIP = { ...STAND, eye: 0.06, lean: 1.0, bow: 0.9, nod: 0.3, hair: 1.5, mouth: [0.3, 0, 0.4], hip: [10, -104], handB: [150, -50], handA: [-30, -190], look: [0.65, 0.3], footA: [-40, -30], footB: [10, 0] };

  const pain = (t, from) => {
    const a = ALLOW, T = at1 + t;
    const l = arrive(new Line(8.5), from);
    const n = a.yes.filter((q) => t >= q - 0.03).length;
    if (t < a.fall + 0.09) {
      const i = Math.max(0, n - 1);
      const pose = t >= a.fall ? TIP : t >= a.sigh ? (t < a.sigh + 0.08 ? WEAR[3] : EMPTY) : n === 0 ? WEAR[0] : mix(WEAR[Math.max(0, i - 1)], WEAR[i], i !== 4 && t < a.yes[i] + 0.08 ? 0.5 : 1);
      you(l, HX, 0, speak({ ...pose, handB: [pose.handB[0], pose.handB[1] + (loud(T) > 0.3 ? -14 : 0)] }, T), { s: K });
      climb(l, HX);
    } else {
      // Down. The arm is still going.
      const since = t - a.fall - 0.09;
      const squash = since < 0.085 ? 0.82 : since < 0.17 ? 1.05 : 1;
      flat(l, FX, 0, { s: FK * squash, hair: since < 0.17 ? 1.5 : 0.6, eye: loud(T) > 0.1 ? 0.2 : 0.06, mouth: lips(T, [0.25, -0.2, 0]), hand: t < a.full ? step(t % 0.333, 0, [-9, 0, -12, -3]) : 0 });
      const hx = FX + 466 * FK * squash;
      if (tall) climb(l, hx - 90); else l.add(hx + 30, -30, 0.3).add(hx + 20, -205, 0.1).add(470, -238, 0.1).add(432, -300, 0.1).add(430, -740, 0.1);
    }
    S.lines(l, PAGE);
    const keys = [[0, "START"], [0.25, "you", 0, inOut], [0.36, "row0"], ...a.yes.slice(0, 7).map((q, i) => [q, "yes" + i]), [a.yes[6] + 0.5, "yes7"], [a.yes[7], "yes7"], [a.full, "END"]];
    return { line: l, upto: Math.max(0, penAt(l, keys, t)), still: t > a.full + 0.06 };
  };

  const ziro = (t, from) => {
    const a = ALLOW2, T = at2 + t;
    const l = arrive(new Line(8.5), from);
    const [cx, cy, r] = SIGN;
    let pose = speak({ ...STAND, look: [0.7, -0.25], pupil: [0.7, -0.6], nod: -0.08, mouth: [0.4, 0.9, 0], ...(t > a.session && t < a.session + 1.5 ? { handB: [96, -236], bendB: -1, point: 1 } : {}) }, T);
    if (t > a.on) pose = { ...STAND, look: [0.8, 0.05], pupil: [0.8, 0.3], mouth: [0.4, 0.9, 0], handA: [-50, -140], bendA: -1 };
    if (t > a.brake + 0.12) pose = { ...STAND, look: [0.8, -0.05], pupil: [0.9, -0.2], eye: 1.35, hair: 1.35, mouth: [0.2, 0, 0], lean: -0.08 };
    if (t > a.hold + 0.75) pose = { ...STAND, look: [0.8, -0.05], pupil: [0.9, -0.3], eye: 0.7, mouth: [0.24, -0.1, 0], handB: [34, -226], bendB: 1, point: 0.3, lean: 0.06 }; // hand on chin
    you(l, HX, 0, pose, { s: K });
    climb(l, HX);
    const { x, y, size } = PAGE;
    const q = write(l.mark("row0").add(x - 20, y, 0.12), "allow?", x, y, size, { press: 0.8 });
    const [sx, sy] = tall ? [x, y + 122] : [q + 34, y];
    if (tall) l.mark("rest").add(q + 14, y + 20, 0.12).add(q - 60, y + 38, 0.1).add(x + 60, y + 38, 0.1).add(x - 26, y + 70, 0.1); else l.mark("rest");
    const e = write(l, "for session", sx, sy, size, { press: 1 });
    l.mark("tick").add(e + 14, sy - 22, 0.3); S.tick(l, e + 22, sy - 26, 1.25);
    // Then it runs, along the ground, and nobody has to say yes to any of it.
    l.mark("run");
    if (!tall) l.add(e + 130, sy + 90, 0.12).add(e + 40, -230, 0.12).add(520, -150, 0.12).add(400, -40, 0.3);
    let px = tall ? x : 420;
    const ks = tall ? size : 1.62;
    ["npm test", "edit"].forEach((w, i) => {
      const py = tall ? sy + 122 * (i + 1) : -2;
      if (tall) { const x0 = i ? px : e + 100; l.add(x0 + 10, py - 82, 0.12).add(x0 - 70, py - 80, 0.1).add(x + 60, py - 80, 0.1).add(x - 26, py - 54, 0.1); px = x; }
      px = write(l, w, px, py, ks, { press: 0.8 });
      S.tick(l, px + 10, py - 14, ks * 0.66);
      px += 62 * ks;
    });
    if (tall) l.add(430, sy + 290, 0.3).add(492, -560, 0.12).add(488, -120, 0.12).add(530, -4, 0.8);
    l.mark("stop").add(cx - 50, 0, 1).add(cx - 14, 2, 1.2, true).add(cx - 10, -90).add(cx - 14, cy + r * 0.93, 1, true);
    const a0 = l.p.length;
    for (let i = 0; i <= 8; i++) { const b = Math.PI / 8 + (i + 1) * (Math.PI / 4); l.add(cx + Math.cos(b) * r * (1 + 0.02 * Math.sin(i * 2)), cy + Math.sin(b) * r * (1 - 0.015 * Math.cos(i * 3)), 1.2, true); }
    l.add(cx + 14, cy + r * 0.95, 1.1, true).add(cx + 10, -60).add(cx + 14, 0, 1, true).add(cx + 13, cy + r * 0.92, 0.3);
    // Into the sign round the edge, so that no thread runs through a word.
    const z = r / 290, L1 = cy - 34 * z, L2 = cy + 116 * z, zs = 2.3 * z;
    l.mark("words").add(cx - 110 * z, cy + 232 * z, 0.08).add(cx - 226 * z, cy + 150 * z, 0.08).add(cx - 250 * z, cy - 60 * z, 0.08).add(cx - 214 * z, L1 - 4, 0.12);
    write(l, "git push", cx - 192 * z, L1, zs);
    l.add(cx + 224 * z, L1 - 16, 0.1).add(cx + 246 * z, cy + 90 * z, 0.08).add(cx + 170 * z, cy + 196 * z, 0.08).add(cx - 60 * z, cy + 205 * z, 0.08).add(cx - 214 * z, cy + 150 * z, 0.08).add(cx - 226 * z, L2 - 60 * z, 0.08);
    write(l, "--force?", cx - 206 * z, L2, zs * 1.06, { press: 1.2 });
    l.solids.push({ done: a0 + 8, layers: [{ poly: [[a0, a0 + 8]], stroke: [[a0, a0 + 8]] }] });
    const keys = [[0, "rest"], [a.write[0], "rest"], [a.write[1], "tick"], [a.tick, "tick"], [a.tick + 0.14, "run"], [a.run, "run"], [a.run + 0.16, "run", 500], [a.brake, "stop"], [a.brake + 0.1, "stop", 40], [a.brake + 0.42, "words"], [a.sign, "END"]];
    return {
      line: l, upto: t > a.sign ? Infinity : penAt(l, keys, t), still: t > a.hold + 2,
      marks: [
        { ...under("for session", sx, sy, size), u: t < a.on ? 0 : clamp(spoken(T, "on-it") * 1.05) },
        { ...under("--force?", cx - 206 * z, L2, zs * 1.06), u: spoken(T, "hold-on") },
      ],
    };
  };
  return {
    there: 0.25,
    pain, ziro,
    painCam: tall ? [[0.5, 540, 1], [99, 540, 1]] : [[0.5, 900, 1], [99, 930, 1]],
    ziroCam: tall ? [[1.2, 540, 1], [99, 540, 1]] : [[0.3, 930, 1], [99, 930, 1]],
  };
}

/* ---------- 3. mornings ---------- */

function days(tall) {
  const W = tall ? 1010 : 1450;
  const HX = tall ? 330 : 560, K = 1.4, SUN = tall ? [95, 92] : [150, 128];
  const PLAN = tall ? [470, -1190, 500, 420] : [800, -690, 620, 430];
  const at1 = STORY.days.from, at2 = STORY.days.again;
  const N = tall ? 1010 : 1640; // where day two is, with Ziro
  const FAR = 7;
  /** From the stop sign, down its pole and back to the left edge: a new row. */
  const arrive = (l, [x, y], floor) => {
    const [cx] = tall ? [775] : [1470], r = tall ? 262 : 290, z = r / 290, dx = x - (cx + 160 * z);
    const X = x - (tall ? 158 : 160) + 0 * dx;
    l.add(x, y, 1.2).add(x - 10, y + 60 * z, 0.1).add(X + 50, y + 116 * z, 0.1).add(X + 13, y + 180 * z, 0.3).add(X + 12, floor - 8, 0.8, true);
    return l.add(X + 110, floor + 2, 1).add(X + (tall ? 230 : 330), floor + 60).add(X + (tall ? 210 : 320), floor + 190).add(X - 120, floor + 236).add(lerp(X, 0, 0.5), floor + 215).add(260, floor + 235).add(-150, floor + 300).add(-250, -500).add(-210, -60).add(-120, 0);
  };
  const TALK = [
    { ...STAND, mouth: [0.4, 0.7, 0], handB: [118, -226], handA: [-96, -196], bendA: -1, bendB: -1, look: [0.7, -0.15], pupil: [0.6, -0.4], eye: 1.1 },
    { ...STAND, lean: 0.24, bow: 0.5, eye: 0.5, hair: 0.65, mouth: [0.3, -0.3, 0], handB: [104, -158], bendB: -1, handA: [10, -64], look: [0.65, 0.1], pupil: [0.6, 0], head: [6, 6] },
  ];
  /** Morning `d`: the ground becomes a sun, then you, then what you explain. */
  const morning = (l, d, T, down) => {
    const x = d * W;
    l.mark("sun" + d);
    S.sunrise(l, x + SUN[0], SUN[1] * (1 - d * 0.12), { rays: [7, 6, 4][d], tired: d * 0.45, seed: 3 + d });
    l.mark("you" + d);
    if (d < 2) {
      const g = TALK[d], beat = loud(T);
      const pose = down > 0
        ? { ...g, handB: [70, -112], handA: [-50, -110], bendA: 1, bendB: 1, look: [0.6, 0.2], pupil: [0.5, 0.8], eye: 0.8 - d * 0.4, mouth: [0.2, -0.5, 0], nod: 0.12 }
        : speak({ ...g, handB: [g.handB[0] + beat * 10, g.handB[1] - beat * 16], handA: [g.handA[0], g.handA[1] - beat * 12] }, T);
      you(l, x + HX, 0, pose, { s: K, hold: true });
      l.mark("plan" + d);
      const from = l.p.length - 1;
      const [px, py, pw, ph] = PLAN;
      S.plan(l, x + px + d * (tall ? 125 : 20), py + d * 150, pw * (1 - d * 0.24), ph * (1 - d * 0.3), d * 0.62);
      l.add(x + W - 60, d ? -160 : -210, 0.2);
      S.drop(l, from, down);
      l.add(x + W, 0);
    }
  };
  const pain = (t, from, floor) => {
    const a = DAYS, T = at1 + t;
    const l = arrive(new Line(8.5), from, floor);
    morning(l, 0, T, seg(t, a.fall[0], a.fall[0] + 0.3));
    morning(l, 1, T, seg(t, a.fall[1], a.fall[1] + 0.3));
    morning(l, 2);
    const x = 2 * W + (tall ? 250 : 420), s = tall ? 1.42 : 1.5;
    const m = lips(T, [0.25, -0.3, 0]);
    flat(l, x, 0, { s, eye: loud(T) > 0.15 ? 0.3 : 0.06, mouth: m, hand: loud(T) > 0.4 ? -16 : 0 });
    // The cat has found the highest, warmest place in the room.
    l.mark("cat").add(x + 640 * s / 1.3, -170 * s, 0.08).add(x + 250 * s, -250 * s, 0.08);
    S.cat(l, x + 152 * s, -158 * s, 0.98, { tail: t > a.cat + 0.5 ? step((t - a.cat - 0.5) % 1.1, 0, [4, 14, 20, 12, 0, -6, -8, -4, 0, 0]) : 0, up: t > a.meow && t < a.meow + 0.42 ? 1 : 0 });
    l.mark("last").add(x + 300 * s, -240 * s, 0.08).add(x + 480 * s, -120 * s, 0.08);
    // What is left of the explanation.
    l.add(x + 500 * s, -18, 0.4).add(x + 520 * s, -50).add(x + 545 * s, -20).add(x + 565 * s, -46).add(x + 590 * s, -4).add(x + 640 * s, 0);
    const keys = [[0, "START"], [a.sun[0], "sun0", 0, inOut], [a.sun[0] + 0.22, "you0"], [a.at[0] - 0.05, "plan0"], [a.at[0] + 1.75, "sun1", -40],
      [a.sun[1], "sun1", -20], [a.sun[1] + 0.2, "you1"], [a.at[1] - 0.04, "plan1"], [a.at[1] + 1.25, "sun2", -40],
      [a.sun[2], "sun2", -20], [a.sun[2] + 0.16, "you2"], [a.at[2] - 0.04, "cat"], [a.cat + 0.12, "last"], [a.at[2] + 0.75, "last", 300], [a.at[2] + 1.3, "END"]];
    return { line: l, upto: Math.max(0, penAt(l, keys, t)), still: t > a.meow + 0.3 };
  };

  // Day two. Everything you were about to say is on the wall.
  const T0 = tall ? [N + 96, -1235, 2.55, 165] : [N + 60, -690, 2.75, 172];
  const NOTES = ["how it works,", "where it lives,", "and why."];
  const YX = tall ? N + 700 : N + 1330, YK = tall ? 1.7 : 1.78;
  const ziro = (t, from, floor) => {
    const a = DAYS2, T = at2 + t;
    const l = arrive(new Line(8.5), from, floor);
    morning(l, 0, 0, 0);
    // This time it does not fall down.
    const [nx, ny, k, gap] = T0;
    l.mark("go").add(N - 120, -8, 0.8).add(N - 20, -30, 0.5).add(N + 10, -240, 0.12).add(N + (tall ? 40 : 6), ny + 60, 0.1).mark("notes");
    NOTES.forEach((w, i) => {
      if (i) { const y = ny + i * gap, e = nx + measure(NOTES[i - 1], k); l.add(e + 26, y - gap * 0.62, 0.1).add(e - 60, y - gap + 58, 0.08).add(nx + 200, y - gap + 60, 0.08).add(nx - 34, y - gap + 74, 0.08).add(nx - 40, y - 40, 0.08); }
      write(l, w, nx, ny + i * gap, k);
    });
    const e = nx + measure(NOTES[2], k), sx = N + (tall ? 250 : 560);
    l.mark("sun").add(e + 60, ny + 2 * gap + 10, 0.1);
    if (tall) l.add(e - 40, ny + 2 * gap + 84, 0.08).add(nx + 60, ny + 2 * gap + 96, 0.08).add(N + 50, -640, 0.08).add(N + 40, -120, 0.1);
    else l.add(e + 20, -232, 0.08).add(sx - 200, -190, 0.08).add(sx - 230, -30, 0.2);
    S.sunrise(l, sx, tall ? 130 : 118, { rays: 7, seed: 3 });
    l.mark("you");
    const start = { ...STAND, lean: 0.06, look: [0.75, -0.15], pupil: [0.7, -0.4], handB: [92, -262], bendB: 1, point: 1, eye: 1.15, mouth: [0.3, 0, 0.75] };
    // He has the breath for it, and the finger. Then he reads.
    const pose = t < a.say + 0.3 ? start
      : t < a.shut ? { ...start, look: [0.85, -0.3], pupil: [1, -0.9], eye: 1.4, mouth: [0.2, 0, 0.45] }
      : t < a.shut + 0.17 ? { ...start, handB: [80, -220], look: [0.85, -0.2], pupil: [1, -0.6], eye: 1.2, mouth: [0.2, 0, 0], point: 0.4 }
      : { ...STAND, lean: -0.05, look: [0.7, -0.15], pupil: [0.7, -0.5], eye: 0.75, mouth: [0.42, 1, 0], handA: [-52, -140], bendA: 1, handB: [48, -104] };
    you(l, YX, 0, pose, { s: YK, f: -1 });
    l.mark("out").add(YX + 120, 0);
    const keys = [[0, "go", -40], [a.go, "go"], [a.notes[0], "notes"], [a.notes[1], "sun"], [a.sun + 0.06, "sun", 500], [a.you, "you"], [a.you + 0.14, "END"]];
    const [px, py, pw, ph] = PLAN;
    const V = spoken(T, "notes");
    return {
      line: l, upto: t > a.you + 0.14 ? Infinity : penAt(l, keys, t), still: t > a.shut + 0.62,
      marks: [
        { d: path([[0, 0.14], [0.95, 0.02], [0.08, 0.42], [1.0, 0.3], [0.28, 0.76], [0.92, 0.72], [0.34, 1.04], [0.86, 1.0]].map(([u, v]) => [px + pw * u, py + ph * v])), nib: 66, angle: -1.45, u: seg(t, a.keep, a.keep + 0.34) },
        ...NOTES.map((w, i) => ({ ...under(w, nx, ny + i * gap, k), u: clamp(V * 3.2 - i * 1.05) })),
      ],
    };
  };
  const day = (d) => (tall ? [d * W + 545, 1] : [d * W + 760, 1.12]);
  const a = DAYS, b = DAYS2, two = tall ? [N + 540, 1] : [N + 830, 1];
  return {
    there: DAYS.sun[0], glide: 0.8,
    pain, ziro,
    // Half a second to the next morning, so that five or six pictures carry the move.
    painCam: [[0.42, ...day(0)], [a.fall[0] - 0.08, ...day(0)], [a.at[1] + 0.09, ...day(1)], [a.fall[1] - 0.08, ...day(1)], [a.at[2] + 0.09, ...day(2)], [FAR, ...day(2)]],
    ziroCam: [[b.go - 0.06, ...day(0)], [b.notes[0] + 0.12, ...two], [99, ...two]],
  };
}

/* ---------- 4. the road ---------- */

export const EDGE = (tall) => (tall ? 1130 : 1830);
function road(tall) {
  const HX = tall ? 190 : 230, K = tall ? 1.42 : 1.5, G = 75; // the road is a little below the horizon
  const g = tall ? (x, y) => [350 + (x - 560) * 0.84, y > 0 ? y : y * 1.5] : (x, y) => [x + 30, y];
  const at1 = STORY.road.from, at2 = STORY.road.again;
  const E = EDGE(tall);
  const arrive = (l, [x, y], flag) => {
    l.add(x, y).add(x + 60, 0).add(tall ? 60 : 120, 1, 1);
    S.hill(l, g, flag);
    l.add(...g(520, 36), 0.08).add(-60, 38, 0.1).add(-110, 46, 0.3).add(-116, 66, 0.9).add(-70, G + 1, 1).mark("road");
    return l;
  };
  const pain = (t, from) => {
    const a = ROAD, T = at1 + t;
    const l = arrive(new Line(8.5), from, 0);
    const lip = E - 6; // where the paper stops
    // He watches it go by, runs after it, gets a foot on it, and goes along.
    let x = HX, pose, s = K;
    if (t < a.turn - 0.1) pose = { ...STAND, look: [0.75, 0.1], pupil: [0.8, 0.4], mouth: [0.35, 0.6, 0] };
    else if (t < a.no + 0.1) pose = { ...STAND, look: [0.8, 0], pupil: [1, 0.1], eye: 1.4, hair: 1.3, lean: -0.1, mouth: [0.2, 0, 0.4], handB: [60, -160], bendB: -1 };
    else if (t < a.grab) { x = lerp(HX, lip - (tall ? 330 : 400), seg(t, a.no + 0.1, a.grab)); pose = walking(x, 1, K, 1); }
    else {
      const u = outHard(seg(t, a.grab, a.stop));
      x = lerp(lip - (tall ? 330 : 400), lip - 118, u);
      const w = t < a.stop ? step((t * 1) % 0.25, 0, [0, 8, -6]) : 0;
      pose = { ...STAND, lean: -0.46 + 0.1 * (u > 0.95), hair: 1.9, eye: 1.6, mouth: [0.4, 0, 0.5], handA: [-122, -196 + w * 2], handB: [66, -250 - w * 2], bendA: -1, bendB: -1, footA: [18, 0], footB: [98, -3], hip: [-6, -112 + w * 0.4], look: [0.75, 0.05], pupil: [0.8, 0.4] };
      if (t > a.stop) pose = { ...pose, lean: -0.2, hair: 1.6, look: [0.7, 0.2], pupil: [0.8, 0.9], mouth: [0.3, -0.5, 0], handA: [-96, -150], handB: [92, -170] };
    }
    you(l, x, G, speak(pose, T), { s });
    l.mark("ahead").add(Math.max(x + 120, lip - 90), G + 2, 1.5).mark("edge").add(lip, G + 4, 1.9, true).add(lip + 26, G + 26, 2.6).add(lip + 90, G + 40, 2.2).add(lip + 190, G + 16, 2).add(lip + 290, G + 46, 1.9).add(lip + 400, G + 12, 1.8).add(lip + 520, G + 40, 1.6).add(lip + 640, G + 4, 1.5);
    const you0 = l.lengthAt("road");
    // Where the tip is is a place on the ground; the line is longer where it goes round you.
    const tipX = t < a.turn ? lerp(-70, g(700, 0)[0], seg(t, a.you - 0.05, a.turn)) : lerp(g(700, 0)[0], lip, seg(t, a.turn, a.edge) ** 1.1);
    const s2 = l.sample();
    let upto = Infinity;
    if (t < a.you) upto = you0 * inOut(seg(t, 0, a.you));
    else if (t < a.edge) { upto = you0; for (let i = s2.length - 1; i >= 0; i--) if (s2[i].x <= tipX && Math.abs(s2[i].y - G) < 14) { upto = s2[i].at; break; } upto = Math.max(upto, l.lengthAt("ahead") * (tipX > x + 60 ? 1 : 0)); }
    else upto = lerp(l.lengthAt("edge"), l.length - 180, outHard(seg(t, a.edge, a.stop)));
    return { line: l, upto, still: t > a.stop + 0.1 };
  };
  const ziro = (t, from) => {
    const a = ROAD2, T = at2 + t;
    const there = t > a.there;
    const l = arrive(new Line(8.5), from, there ? (t > a.there + 0.5 ? 1.2 : 1 + (t - a.there) * 9) : 0);
    const windup = { ...STAND, lean: -0.1, handB: [18, -186], bendB: 1, look: [0.8, 0], pupil: [0.9, 0], eye: 1.1, mouth: [0.2, 0, 0] };
    const point = { ...STAND, lean: 0.12, handA: [-62, -116], handB: [tall ? 128 : 150, tall ? -262 : -250], bendB: -1, point: 1, look: [0.8, -0.1], pupil: [0.7, -0.5], mouth: [0.4, 0.5, 0] };
    const proud = { ...STAND, lean: -0.05, handA: [-40, -142], bendA: 1, handB: [36, -140], bendB: 1, look: [0.75, -0.25], pupil: [0.7, -0.7], eye: 0.75, mouth: [0.42, 1, 0], nod: -0.08 };
    const pose = t < a.point ? STAND : t < a.say - 0.02 ? windup : !there ? speak(point, T) : proud;
    you(l, HX, G, pose, { s: K });
    const way = S.WAY.map(([x, y]) => g(x, y));
    l.mark("fork").add(way[0][0] - 60, G + 2, 1.05).mark("way");
    way.forEach(([x, y]) => l.add(x, y, 1.25));
    const V = spoken(T, "turning");
    const go = t < a.go ? 0 : inOut(clamp(0.35 * V + 0.65 * seg(t, a.go, a.there)));
    const wait = l.lengthAt("fork") + (t < a.point ? 0 : t < a.go ? step(t % 0.25, 0, [10, 4, 14]) : 0);
    const upto = t < a.go ? wait : lerp(wait, l.length, go);
    return { line: l, upto: go >= 1 ? Infinity : upto, still: t > a.there + 0.42, marks: [{ d: path(way), nib: 70, angle: -1.35, u: go }] };
  };
  const at = tall ? 505 : 850;
  return {
    there: ROAD.you,
    pain, ziro,
    painCam: [[0.42, at, 1, G], [ROAD.no + 0.25, at, 1, G], [ROAD.edge + 0.05, at + (tall ? 392 : 740), 1, G], [99, at + (tall ? 402 : 760), 1, G]],
    ziroCam: [[0.3, at, 1, G], [99, at, 1, G]],
  };
}

/* ---------- 5. the cable ---------- */

function plug(tall) {
  const A = tall ? [205, -1230] : [170, -660], B = tall ? [490, -1230] : [440, -660], PS = 1.35;
  const HX = tall ? 330 : 1000, K = tall ? 1.42 : 1.5;
  const TALKS = tall ? [[520, -545, 2.3], [520, -372, 2.3]] : [[1235, -600, 2.45], [1245, -420, 2.45]];
  // The cable sags from the plug to your foot; prices hang on it.
  const CABLE = tall
    ? [[0, 90], [60, 160], [240, 200], [440, 204], [615, 216], [748, 322], [620, 470], [230, 510], [-50, 640], [-135, 920], [-95, 1185], [-20, 1230]]
    : [[0, 90], [30, 230], [140, 380], [300, 440], [460, 480], [600, 590], [680, 652], [740, 660]];
  const HANG = tall ? [[2, 1, 1.05], [3, 2, 1.25], [4, 3, 1.4]] : [[2, 1, 1.0], [3, 2, 1.15], [4, 3, 1.3]];
  const at1 = STORY.plug.from, at2 = STORY.plug.again;
  const arrive = (l, [x, y], up) => {
    // Off the top of the hill, down its near side, and back for a new row.
    l.add(x, y).add(x - 100, y - 30, 0.7).add(x - (tall ? 210 : 330), y + 190, 0.7).add(x - (tall ? 300 : 460), y + 470, 0.8).add(x - (tall ? 330 : 520), up + 130, 0.9);
    l.add(lerp(x, 0, 0.62), up + 230).add(lerp(x, 0, 0.85), up + 205).add(-120, up + 250).add(-230, up + 420).add(-210, A[1] - 40).add(A[0] - 150, A[1] + 30);
    l.mark("a").add(A[0] - 86, A[1] + 24);
    S.socket(l, ...A, PS);
    l.add(A[0] + 95, A[1] + 60, 0.9).add(B[0] - 95, B[1] + 56, 0.9);
    return S.socket(l, ...B, PS);
  };
  const cable = (l, P, r, tags, sway = 0) => {
    l.add(B[0] + 60, B[1] - 100, 0.08).add((B[0] + P[0]) / 2, P[1] - 116, 0.08).add(P[0] - 60, P[1] - 60, 0.08).mark("plug");
    S.plug(l, ...P, PS, r);
    const end = CABLE[CABLE.length - 1], X0 = A[0], pts = [];
    CABLE.forEach(([x, y], i) => {
      if (i < 1) return;
      const v = i / (CABLE.length - 1);
      // It is a cable: move the plug and the near end follows, the far end does not.
      const q = [lerp(P[0] + x, X0 + x, clamp(v * 1.6)), lerp(P[1], A[1], clamp(v * 1.6)) + y + sway * Math.sin(v * Math.PI) * 26];
      pts.push(q);
      l.add(...q, 1.05);
      const h = tags && HANG.find((k) => k[0] === i);
      if (h) S.tag(l, ...q, h[1], h[2] * tags[h[1] - 1][0], tags[h[1] - 1][1]);
    });
    return [[P[0] + 3, P[1] + 60 * PS], ...pts, [X0 + end[0] + 60, 0]];
  };
  const toWords = (l) => { const [x, y] = TALKS[0]; const fx = HX + 60 * K; return tall ? l.add(fx + 60, -2, 0.6).add(x - 40 + 60, -200, 0.1).add(x - 34, -400, 0.08).add(x - 36, y + 10, 0.1) : l.add(fx + 40, -4, 0.6).add(x - 50, -120, 0.12).add(x - 46, y + 30, 0.1); };

  const pain = (t, from, up) => {
    const a = PLUG, T = at1 + t;
    const l = arrive(new Line(8.5), from, up);
    const tags = a.tags.map((q) => {
      const u = t - q;
      return [u < 0 ? 0 : u < 0.085 ? 1.25 : u < 0.17 ? 0.94 : 1, u < 0 || u > 1.1 ? 0 : 0.3 * Math.exp(-u * 3.2) * Math.cos(u * 15)];
    });
    cable(l, A, 0, tags);
    l.mark("you").add(HX - 70, 0);
    const chat = { ...STAND, look: [0.75, -0.2], pupil: [0.7, -0.5], mouth: [0.4, 0.8, 0], handB: [92, -196], bendB: -1 };
    const price = { ...STAND, look: [-0.45, -0.1], pupil: [-0.9, -0.2], eye: 1.5, hair: 1.6, mouth: [0.3, 0, 0.3], handA: [-108, -186], bendA: -1, handB: [92, -186], bendB: -1, lean: 0.06 };
    const alone = { ...STAND, lean: 0.08, bow: 0.25, eye: 1.45, hair: 1.1, nod: 0.12, look: [0.6, 0.05], pupil: [0.4, 0.2], mouth: [0.2, -0.4, 0], handA: [-40, -98], handB: [44, -100] };
    const pose = t < a.much - 0.1 ? chat : t < a.dry[0] ? speak(price, T) : t < a.dry[0] + 0.3 ? { ...chat, look: [0.75, -0.2], eye: 1.3, mouth: [0.2, 0, 0.2] } : speak(t > a.hello + 0.45 ? { ...alone, look: [-0.05, 0], pupil: [0, 0] } : alone, T);
    you(l, HX, 0, pose, { s: K });
    const body = l.p.length;
    toWords(l).mark("words");
    const word = l.p.length;
    write(l, "so then we", ...TALKS[0]);
    // The ink goes: first from the word, then from you, then from the cable.
    const d = (lag) => seg(t, a.dry[0] + lag, a.dry[1] + lag);
    const n = l.p.length;
    for (let i = 0; i < n; i++) {
      const q = l.p[i];
      if (i >= word) q.ink = lerp(1, 0.5, seg(t, a.dry[0] - 0.55, a.dry[0]) * ((i - word) / (n - word))) - 0.4 * d(0) * ((i - word) / (n - word) + 0.35);
      else q.ink = 1 - (i >= body - 400 && q.k === l.p[body - 1].k ? 0.5 : 0.58) * d(0.12 + 0.3 * (1 - i / n));
      q.ink = clamp(q.ink, 0.04, 1);
    }
    const keys = [[0, "START"], [a.cable, "a", 0, inOut], [a.cable + 0.2, "plug"], [a.you, "you"], [a.words - 0.04, "words"], [a.much, "words", l.width * 60], [a.dry[0], "END"]];
    return { line: l, upto: t > a.dry[0] ? Infinity : Math.max(0, penAt(l, keys, t)), still: t > a.dry[1] + 0.45 && loud(T) < 0.05 };
  };
  const ziro = (t, from, up) => {
    const a = PLUG2, T = at2 + t;
    const l = arrive(new Line(8.5), from, up);
    const u = seg(t, a.pull, a.dock);
    // Out with a jerk, over, and in: a throw, not a slide.
    const P = u <= 0 ? A : u >= 1 ? B : [lerp(A[0], B[0], inOut(u)), A[1] + Math.sin(u * Math.PI) * 150];
    const wob = t > a.dock ? Math.exp(-(t - a.dock) * 7) * Math.cos((t - a.dock) * 32) : 0;
    const run = cable(l, P, u > 0 && u < 1 ? 0.35 * Math.sin(u * Math.PI) : 0, null, u > 0 && u < 1 ? 0.8 : wob);
    l.mark("you").add(HX - 70, 0);
    const call = { ...STAND, look: [-0.6, -0.15], pupil: [-0.9, -0.5], handA: [-150, tall ? -262 : -240], bendA: 1, handB: [44, -110], mouth: [0.4, 0.6, 0], lean: -0.1, eye: 1 };
    const chat = { ...STAND, look: [0.75, -0.2], pupil: [0.7, -0.5], mouth: [0.4, 0.8, 0], handB: [92, -196], bendB: -1 };
    const end = { ...SIP, hip: [-8, -130], lean: -0.13, bow: 0.12, eye: 0.8, look: [0.72, -0.1], pupil: [0.6, -0.3], mouth: [0.42, 1, 0], handB: [72, -156], handA: [-62, -100], mug: 1.02, footA: [6, 0], footB: [-20, 0] };
    const pose = t < a.dock + 0.17 ? speak(call, T) : t < a.words[1] ? chat : { ...end, steam: t > a.line + 0.45 ? 2 : 1 + (t * 5) % 6.283 };
    you(l, HX, 0, pose, { s: K });
    toWords(l).mark("words");
    const [w1, w2] = TALKS;
    const e = write(l, "so then we", ...w1);
    // Home between the rows, under the first and over the second.
    l.add(e + 20, w1[1] + 26, 0.12).add(e - 60, w1[1] + 34, 0.1).add(w2[0] + 60, w1[1] + 36, 0.1).add(w2[0] - 36, w1[1] + 60, 0.1).mark("rest");
    write(l, "shipped it.", ...w2);
    const keys = [[0, "words"], [a.words[0], "words"], [a.words[1] - 0.7, "rest"], [a.words[1], "END"]];
    return {
      line: l, upto: t > a.words[1] ? Infinity : penAt(l, keys, t), still: t > a.line + 0.45,
      marks: [
        { d: path(run), nib: 50, angle: -1.15, u: t < a.saying ? 0.5 * outHard(seg(t, a.dock, a.saying)) : 0.5 + 0.5 * clamp(spoken(T, "saying") * 1.1) },
        { ...under("shipped it.", ...w2), u: seg(t, a.line, a.line + 0.2) },
      ],
    };
  };
  const c = tall ? [540, 1] : [900, 1];
  return {
    there: PLUG.cable,
    pain, ziro,
    painCam: tall ? [[0.45, ...c], [99, ...c]] : [[0.45, ...c], [99, ...c]],
    ziroCam: [[0.3, ...c], [99, ...c]],
  };
}

/* ---------- 6. the line, and the name ---------- */

function end(tall) {
  const HX = 0, K = 1.12;
  const M = tall ? [405, -560, 6.4] : [450, -440, 5.6]; // the mark
  const at2 = STORY.end.again;
  const ziro = (t, from) => {
    const a = END, T = at2 + t;
    const l = new Line(8.5);
    const [x, y] = from;
    l.add(x, y, 1).add(x + 50, y - 10, 0.5).add(x + 100, y * 0.5, 0.5).add(x + (tall ? 150 : 190), -20, 0.9).add(HX - 200, 1).mark("you");
    const wave = [-104 + (t > a.wave && t < a.wave + 1.2 ? step((t - a.wave) % 0.5, 0, [0, 10, -10, 9, -9, 0]) : 0), -240];
    const hold = { ...STAND, handB: [92, -178], bendB: 1, mouth: [0.42, 1, 0], look: [0.4, 0], pupil: [0.1, 0] };
    const pose = t < a.wave ? hold : t < a.back + 1.05 ? speak({ ...hold, handA: wave, bendA: -1, lean: -0.05 }, T) : { ...hold, handA: [-48, -112], look: [0.72, -0.18], pupil: [0.6, -0.4] };
    you(l, HX, 0, pose, { s: K, hold: true });
    const [hx, hy] = [l.end.x, l.end.y];
    // The line runs out of the hand in slow waves, and swings back to become the mark.
    const v = tall ? 0.55 : 1, out = inOut(seg(t, 0.7, a.dive[0])) * (1 - inOut(seg(t, a.dive[0], a.curl[0] + 0.3))), long = 180 + out * (tall ? 100 : 440);
    l.mark("tail");
    let y1;
    for (let k = 1; k <= 16; k++) {
      const u = k / 16, sag = 92 * v * Math.sin(Math.min(1, u * 1.35) * 1.9) * (1 - out * 0.6);
      y1 = sag + out * (tall ? 52 : 60) * Math.min(1, u * 3) * Math.sin((u * (tall ? 1.5 : 2) - t * 0.9) * Math.PI * 2);
      l.add(hx + long * u, hy + y1, 1);
    }
    l.mark("curl").add(hx + long + 35, hy + lerp(tall ? 16 : 72, y1 - 40, out), 0.9).add(M[0] - 14 * M[2], M[1] + 49 * M[2], 0.7);
    S.mark(l, ...M);
    const keys = [[0, "START"], [0.24, "you", 0, inOut], [0.4, "tail"], [0.5, "curl"], [a.curl[0], "curl"], [a.curl[1], "END", 0, inOut]];
    const at = (p, q) => `${M[0] + (p - 50) * M[2]},${M[1] + (q - 50) * M[2]}`;
    return {
      line: l, upto: t > a.curl[1] ? Infinity : Math.max(0, penAt(l, keys, t)),
      still: t > a.fill + 0.75,
      marks: [
        { d: `${HX - 130},4 ${HX - 30},2 ${HX + 80},4 ${HX + 170},0`, nib: 42, u: spoken(T, "ten") },
        ...[[27, 33.6, 74, 33.4], [68, 40, 32, 60], [27, 66.6, 73, 66.4]].map(([p, q, r, s], i) => ({ d: `${at(p, q)} ${at(r, s)}`, nib: 12.5 * M[2], angle: i === 1 ? 0.35 : -1.45, u: seg(t, a.fill + i * 0.13, a.fill + 0.13 + i * 0.13) })),
      ],
      typed: Math.max(0, (t - a.type) * 110),
    };
  };
  const mid = tall ? [110, 1.62] : [230, 1.6];
  return {
    there: 0.24,
    pain: ziro, ziro,
    type: tall
      ? [{ say: "ziro", x: 80, y: 1290, size: 270, weight: 600, track: -0.06, quick: 5 }, { say: "ziro-agent.com", x: 92, y: 1440, size: 116 }, { say: "Open source.", x: 92, y: 1576, size: 52 }, { say: "Linux, macOS and Windows.", x: 92, y: 1646, size: 52 }]
      : [{ say: "ziro", x: 1018, y: 415, size: 270, weight: 600, track: -0.06, quick: 5 }, { say: "ziro-agent.com", x: 1030, y: 563, size: 104 }, { say: "Open source.", x: 1030, y: 685, size: 46 }, { say: "Linux, macOS and Windows.", x: 1030, y: 747, size: 46 }],
    painCam: [[0, ...mid], [99, ...mid]],
    ziroCam: [[0.4, ...mid], [END.dive[0], ...mid], [END.dive[1], tall ? 390 : 770, 1, tall ? 550 : -35], [99, tall ? 390 : 770, 1, tall ? 550 : -35]],
  };
}

export const BUILD = { files, allow, days, road, plug, end };
