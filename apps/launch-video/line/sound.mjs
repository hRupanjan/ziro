// The soundtrack. One piece of music, played once from beginning to end without a
// cut; two voices; and a few small noises. All recordings are in line/audio (see
// its README).
//
// The same take tells the story: while something goes wrong it sounds as if it
// came from the next room, and when Ziro steps in the door opens. It never stops,
// also not in a rewind, and its last chord is the last stroke of the mark.
// 48 kHz, 16 bit, stereo.
import { ALLOW, ALLOW2, DAYS, DURATION, END, FILES, FILES2, LINES, PLUG2, ROAD, STORY } from "./cues.mjs";
import { decode } from "./decode.mjs";
import { clamp, hash } from "./ink.mjs";

const SR = 48000;
const VOICE = 1.28, MUSIC = 0.082; // the music's loudness, before anybody speaks
const { files, allow, days, road, plug, end } = STORY;
const db = (v) => 10 ** (v / 20);
const soft = (u) => { const v = clamp(u); return v * v * (3 - 2 * v); };

/* ---------- the music ---------- */

const CHORD = 68.86; // seconds into the piece: its last chord
export const HIT = end.again + END.fill + 0.39; // the last stroke of the mark
const MUFFLED = 900, DRY = 0.12; // Hz; how much of the open sound is left behind the door
/** 0 behind the door, 1 in the room. */
export const open = (t) => {
  let v = 0;
  for (const s of [files, allow, days, road, plug]) {
    if (s.from) v = Math.min(v, 1 - soft((t - s.from + 0.2) / 1.6));
    v = Math.max(v, t < s.again - 0.1 ? 0 : soft((t - s.again + 0.1) / 0.9));
  }
  return v;
};
/** Second-order low-pass, run forwards and backwards, so that nothing is delayed
 * and it can be blended with the open sound. */
const muffle = (x) => {
  const w = (2 * Math.PI * MUFFLED) / SR, a = Math.sin(w) / Math.SQRT2, c = Math.cos(w), n = 1 + a;
  const b0 = (1 - c) / 2 / n, a1 = (-2 * c) / n, a2 = (1 - a) / n;
  const pass = (q) => {
    const y = new Float32Array(q.length);
    let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
    for (let i = 0; i < q.length; i++) { const v = b0 * (q[i] + 2 * x1 + x2) - a1 * y1 - a2 * y2; x2 = x1; x1 = q[i]; y2 = y1; y1 = v; y[i] = v; }
    return y;
  };
  return pass(pass(x).reverse()).reverse();
};

/* ---------- the noises ---------- */

/** `hit` seconds into the recording is heard at `at`; only `a` to `b` of it is used. `level`: its peak, dB. */
const fx = (file, at, hit, a, b, level, more) => ({ file, at, hit, a, b, level, rate: 1, pan: 0, ...more });
const f1 = files.from, z1 = files.again, f2 = allow.from, z2 = allow.again, f4 = road.from, z5 = plug.again;
const TICKS = [0.19, 1.19, 2.19, 3.19];
const tick = (at, i, level) => fx("clock", at, TICKS[i % 4], TICKS[i % 4] - 0.03, TICKS[i % 4] + 0.15, level, { pan: -0.35 });
const step = (at, i, level, pan) => (i % 2 ? fx("step-2", at, 0.105, 0.02, 0.3, level, { pan }) : fx("step-1", at, 0.02, 0, 0.23, level, { pan }));
const pencil = (at, a, b, level, more) => fx("pencil", at, a, a, b, level, more);
/** A rewind is the pencil, backwards and faster, softly over the music. */
const unwrite = (s, level) => { const len = s.again - s.turn; return fx("pencil", s.turn, 1.3, 1.3 - Math.min(1.28, len * 1.7), 1.3, level, { rate: -Math.min(1.28, len * 1.7) / len, swell: 0.12 }); };
export const FX_CUES = [
  ...[0.62, 1.12].map((t, i) => tick(f1 + t, i, -27)),
  pencil(f1 + 0.03, 0, 1.35, -29),
  ...[0.1, 0.27, 0.44, 0.6].map((d, i) => step(f1 + FILES.leave + d, i, -24 - i * 2, -0.2 - i * 0.2)),
  ...FILES.pull.map((t, i) => tick(f1 + t, i, -23)), // a minute each
  pencil(z1 + FILES2.write[0] + 0.1, 0, 1.35, -31, { pan: 0.25 }), pencil(z1 + FILES2.tick, 0.6, 0.85, -28, { pan: 0.15 }),
  fx("fall", f2 + ALLOW.fall + 0.1, 0.13, 0, 0.4, -17),
  pencil(z2 + ALLOW2.write[0], 0, 1.35, -31, { pan: 0.2 }),
  fx("sign", z2 + ALLOW2.sign - 0.05, 0.05, 0, 0.4, -20, { pan: 0.3 }),
  fx("mew", days.from + DAYS.meow, 0.1, 0, 0.9, -17, { pan: 0.1 }),
  ...Array.from({ length: 7 }, (_, i) => step(f4 + ROAD.no + 0.16 + i * 0.18, i, -23, -0.4 + i * 0.12)),
  fx("plug", z5 + PLUG2.dock, 0.028, 0, 0.23, -17, { pan: -0.3 }),
  unwrite(files, -27), unwrite(allow, -29), unwrite(days, -30), unwrite(road, -28), unwrite(plug, -31),
];

/** `solo` ("voice", "music" or "fx") leaves the others out, to measure. */
export function synth(solo) {
  const N = Math.round(SR * DURATION);
  const bus = () => [new Float32Array(N), new Float32Array(N)];
  const noise = bus(), send = new Float32Array(N), talk = new Float32Array(N);
  const read = (x, p) => { const i = Math.floor(p), f = p - i; return (x[i] ?? 0) * (1 - f) + (x[i + 1] ?? 0) * f; };

  // One straight copy of the piece, and one behind the door.
  const from = Math.round((CHORD - HIT) * SR), near = decode("music.mp3", 2).map((x) => x.slice(from, from + N)), far = near.map(muffle);
  const loud = Math.sqrt(near.reduce((a, x) => a + x.subarray(0, 60 * SR).reduce((b, v) => b + v * v, 0), 0) / (120 * SR));

  for (const c of FX_CUES) {
    const [x] = decode(`fx/${c.file}.ogg`), r = Math.abs(c.rate), back = c.rate < 0, len = (c.b - c.a) / r;
    const s = Math.round((c.at - Math.abs(c.hit - (back ? c.b : c.a)) / r) * SR), n = Math.round(len * SR), into = (c.swell ?? 0.005) * SR, out = Math.max(into, 1400);
    let top = 0;
    for (let i = Math.floor(c.a * SR); i < c.b * SR; i++) top = Math.max(top, Math.abs(x[i] ?? 0));
    const l = Math.cos(((c.pan + 1) * Math.PI) / 4) * 1.414, q = Math.sin(((c.pan + 1) * Math.PI) / 4) * 1.414, g = db(c.level) / top;
    for (let i = Math.max(0, -s); i < n && s + i < N; i++) {
      const v = read(x, (back ? c.b - (i / SR) * r : c.a + (i / SR) * r) * SR) * g * Math.min(1, i / into, (n - i) / out);
      noise[0][s + i] += v * l; noise[1][s + i] += v * q; send[s + i] += v * 0.9;
    }
  }
  const clips = [];
  const say = (at, len, sample, gain, wet) => {
    const s = Math.round(at * SR), n = Math.round(len * SR);
    for (const [late, g] of [[0, 1], [0.17, wet * 0.35], [0.34, wet * 0.16]]) if (g) for (let i = 0; i < n && s + i < N; i++) talk[s + Math.round(late * SR) + i] += sample(i) * gain * g;
    clips.push([at, at + len]);
  };
  for (const l of LINES) { const [x] = decode(`voices/${l.file}.ogg`); say(l.at, x.length / SR, (i) => x[i], l.gain, l.wet); }

  // Under a voice the music steps back 6 dB, slowly, and it stays there through a breath.
  clips.sort((a, b) => a[0] - b[0]);
  const held = clips.reduce((a, [p, q]) => { const l = a[a.length - 1]; if (l && p - l[1] < 1.8) l[1] = Math.max(l[1], q); else a.push([p, q]); return a; }, []);
  const under = (t) => Math.max(0, ...held.map(([a, b]) => Math.min(soft((t - a) / 0.7 + 0.5), soft((b - t) / 0.7 + 0.5))));
  const bed = Array.from({ length: Math.ceil(N / 480) + 2 }, (_, i) => { const t = i / 100, g = (MUSIC / loud) * (1 - 0.53 * under(t)) * soft(t / 1.2), o = open(t); return [g * (o + DRY * (1 - o)), g * 0.9 * (1 - o)]; });

  // One soft room for everybody: sparse echoes, dying away in a quarter of a second.
  const wet = bus(), dry = Float32Array.from(send, (v, i) => v + talk[i] * 0.55);
  const room = (into, x, long, level, seed) => {
    const taps = Array.from({ length: Math.round(long * 4 * 900) }, (_, i) => {
      const t = 0.006 + (i + hash(seed + i)) / 900;
      return [Math.round(t * SR), (hash(seed + i + 5e4) < 0.5 ? -1 : 1) * Math.exp(-t / long) * level];
    });
    for (const [d, g] of taps) for (let i = 0; i < N - d; i++) into[i + d] += x[i] * g;
  };
  let a = 0;
  for (let i = 0; i < N; i++) { a += 0.35 * (dry[i] - a); dry[i] = a; } // a room with a carpet
  [0, 1].forEach((k) => room(wet[k], dry, 0.06, 0.05, 1e3 + k * 1e5));
  const limit = (x) => (Math.abs(x) < 0.55 ? x : Math.sign(x) * (0.55 + 0.29 * Math.tanh((Math.abs(x) - 0.55) / 0.29)));
  const has = (part) => !solo || solo === part;
  const buf = Buffer.alloc(44 + N * 4);
  buf.write("RIFF", 0); buf.writeUInt32LE(36 + N * 4, 4); buf.write("WAVEfmt ", 8);
  buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(2, 22);
  buf.writeUInt32LE(SR, 24); buf.writeUInt32LE(SR * 4, 28); buf.writeUInt16LE(4, 32); buf.writeUInt16LE(16, 34);
  buf.write("data", 36); buf.writeUInt32LE(N * 4, 40);
  for (let i = 0; i < N; i++) {
    const j = Math.floor(i / 480), u = (i % 480) / 480, mix = (k) => bed[j][k] + (bed[j + 1][k] - bed[j][k]) * u;
    const m = has("music") ? 1 : 0, f = has("fx") ? 1 : 0, v = has("voice") ? VOICE : 0;
    const out = Math.min(1, (N - i) / (SR * 0.25));
    for (const k of [0, 1]) buf.writeInt16LE(Math.round(limit(((near[k][i] ?? 0) * mix(0) + (far[k][i] ?? 0) * mix(1)) * m + noise[k][i] * f + talk[i] * v + (solo ? 0 : wet[k][i])) * out * 32767), 44 + i * 4 + k * 2);
  }
  return buf;
}
