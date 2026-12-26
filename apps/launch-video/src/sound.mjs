// The soundtrack, computed sample by sample. No recordings, no samples: sine
// waves, filtered noise from a seeded generator, and envelopes, placed on the
// same cues as the picture. Returns a 48 kHz 16-bit stereo WAV.
import { AT, BURST, DURATION, PRESS, WORDS } from "./cues.mjs";

const SR = 48000;
const TAU = Math.PI * 2;
const note = (n) => 440 * 2 ** ((n - 69) / 12); // MIDI number to Hz

export function synth() {
  const N = SR * DURATION;
  const L = new Float32Array(N);
  const R = new Float32Array(N);
  const send = new Float32Array(N); // into the echo

  let seed = 20261226;
  const rnd = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 2147483648 - 1;
  };

  /** Mix a voice in. `f(t)` is the signal, `pan` -1..1, `wet` its share of echo. */
  const add = (at, len, gain, f, pan = 0, wet = 0) => {
    const s = Math.round(at * SR);
    const n = Math.min(Math.round(len * SR), N - s);
    const gl = gain * Math.cos(((pan + 1) * Math.PI) / 4) * 1.414;
    const gr = gain * Math.sin(((pan + 1) * Math.PI) / 4) * 1.414;
    for (let i = 0; i < n; i++) {
      const t = i / SR;
      const fade = Math.min(1, (n - i) / 480, i / 48); // no clicks at either end
      const v = f(t) * fade;
      L[s + i] += v * gl;
      R[s + i] += v * gr;
      send[s + i] += v * gain * wet;
    }
  };

  const kick = (at, g = 0.5) => add(at, 0.32, g, (t) => Math.sin(TAU * (46 * t + 16 * (1 - Math.exp(-t * 34)) * 0.12 * 2)) * Math.exp(-t * 11));
  const tick = (at, g = 0.08, pan = 0) => {
    let last = 0;
    add(at, 0.05, g, (t) => { const n = rnd(); const hp = n - last; last = n; return hp * Math.exp(-t * 130); }, pan);
  };
  const pluck = (at, n, g = 0.12, pan = 0, len = 0.7) => {
    const f = note(n);
    add(at, len, g, (t) => (Math.sin(TAU * f * t) + 0.35 * Math.sin(TAU * 2 * f * t) * Math.exp(-t * 9) + 0.12 * Math.sin(TAU * 3 * f * t) * Math.exp(-t * 16)) * Math.exp(-t * 6), pan, 0.5);
  };
  const bass = (at, n, len, g = 0.2) => {
    const f = note(n);
    add(at, len, g, (t) => Math.tanh(1.6 * Math.sin(TAU * f * t) + 0.3 * Math.sin(TAU * 2 * f * t)) * Math.min(1, t * 60) * Math.exp(-t * 2.4));
  };
  const pad = (at, notes, len, g = 0.035) => {
    notes.forEach((n, i) => {
      const f = note(n);
      add(at, len, g, (t) => (Math.sin(TAU * f * t) + Math.sin(TAU * f * 1.003 * t + 1)) * Math.min(1, t / 0.9) * Math.min(1, (len - t) / 0.7), i % 2 ? 0.5 : -0.5, 0.3);
    });
  };
  /** Air rushing in: band-limited noise that opens as it approaches `at`. */
  const riser = (at, len, g = 0.16) => {
    let a = 0, b = 0;
    add(at - len, len, g, (t) => { const k = 0.01 + 0.22 * (t / len) ** 2; a += k * (rnd() - a); b += k * (a - b); return (a - b) * 3 * (t / len) ** 2.2; });
  };
  const impact = (at, g = 0.75) => {
    add(at, 1.6, g, (t) => Math.sin(TAU * (38 * t + 1.6 * (1 - Math.exp(-t * 22)))) * Math.exp(-t * 3.4), 0, 0.25);
    let a = 0;
    add(at, 0.35, g * 0.5, (t) => { a += 0.25 * (rnd() - a); return a * Math.exp(-t * 16); }, 0, 0.5);
  };
  const thud = (at, g = 0.3, pan = 0) => add(at, 0.2, g, (t) => Math.sin(TAU * (90 * t + 1.1 * (1 - Math.exp(-t * 60)))) * Math.exp(-t * 20), pan, 0.3);
  const chime = (at, notes, g = 0.09) => notes.forEach((n, i) => pluck(at + i * 0.09, n, g, i % 2 ? 0.35 : -0.35, 1.2));

  /* opening: unease, then the slam */
  pad(0, [33, 40, 45], AT.slam + 0.1, 0.06);
  for (let i = 0; i < 12; i++) {
    const t = BURST.from + i * BURST.every;
    pluck(t, [57, 60, 63, 58, 64, 61, 66, 63, 67, 65, 69, 68][i], 0.07, i % 2 ? 0.6 : -0.6, 0.3);
    tick(t, 0.12, i % 2 ? 0.6 : -0.6);
  }
  riser(AT.slam + 0.1, 1.3, 0.3);
  impact(AT.slam + 0.1, 0.8);
  impact(AT.title, 0.4);
  riser(AT.rules, 0.9, 0.14);

  /* the groove, from the title to the end card */
  const roots = [33, 33, 29, 31]; // A A F G, one bar (2 s) each
  const chords = [[57, 60, 64], [57, 60, 67], [53, 57, 60], [55, 59, 62]];
  for (let bar = 0; AT.title + bar * 2 < AT.end; bar++) {
    const at = AT.title + bar * 2;
    const len = Math.min(2, AT.end - at);
    const root = roots[bar % 4];
    pad(at, chords[bar % 4], len + 0.6, 0.03);
    for (let b = 0; b * 0.5 < len; b++) {
      const t = at + b * 0.5;
      if (at >= AT.rules - 1.5) kick(t, 0.42);
      bass(t + (b % 2 ? 0.25 : 0), root + (b === 3 ? 12 : 0), 0.45, 0.17);
      if (t + 0.25 < AT.end) tick(t + 0.25, 0.09, 0.25);
    }
    for (let s = 0; s * 0.25 < len; s++) {
      if (at + s * 0.25 >= AT.rules) pluck(at + s * 0.25, chords[bar % 4][[0, 1, 2, 1, 0, 2, 1, 2][s]] + 12, 0.032, s % 2 ? 0.45 : -0.45, 0.4);
    }
  }

  /* what happens on screen, heard */
  thud(AT.rules + 1.7, 0.3); thud(AT.rules + 3.45, 0.38);
  thud(AT.gate + 0.8, 0.42); // stopped
  tick(AT.gate + PRESS, 0.3); chime(AT.gate + PRESS + 0.05, [69, 76, 81], 0.1); // allowed
  chime(AT.wall + 0.95, [76], 0.1);
  thud(AT.wall + 2.04, 0.45, 0.5); thud(AT.wall + 3.04, 0.45, -0.5); // two hits on the wall
  [1.9, 2.5, 3.0].forEach((t, i) => chime(AT.team + t + 0.46, [69 + [0, 3, 7][i]], 0.11));
  riser(AT.tools + 2.05, 1.6, 0.08); chime(AT.tools + 2.8, [72, 79], 0.1);
  for (let i = 0; i < 32; i++) tick(AT.steer + 1.05 + i * 0.028, 0.05, 0.1);
  thud(AT.steer + 2.25, 0.35); chime(AT.steer + 3.35, [72, 76, 79], 0.09);
  WORDS.forEach((_, i) => { tick(AT.words + i * 0.5, 0.25); pluck(AT.words + i * 0.5, 69 + [0, 3, 7, 10, 12, 15][i], 0.09, i % 2 ? 0.4 : -0.4, 0.3); });

  /* home */
  riser(AT.end, 0.8, 0.2);
  impact(AT.end, 0.7);
  pad(AT.end, [45, 52, 57, 61, 64], DURATION - AT.end, 0.045);
  chime(AT.end + 0.35, [69, 73, 76, 81], 0.1);

  /* echo: two taps, crossed, a little darker each time round */
  const d1 = Math.round(0.375 * SR), d2 = Math.round(0.25 * SR);
  const eL = new Float32Array(N), eR = new Float32Array(N);
  let lpL = 0, lpR = 0;
  for (let i = 0; i < N; i++) {
    lpL += 0.35 * ((i >= d1 ? send[i - d1] * 0.5 + eR[i - d1] * 0.42 : 0) - lpL);
    lpR += 0.35 * ((i >= d2 ? send[i - d2] * 0.4 + eL[i - d2] * 0.42 : 0) - lpR);
    eL[i] = lpL; eR[i] = lpR;
  }

  /* master: soft limit, fade the last half second, write */
  const buf = Buffer.alloc(44 + N * 4);
  buf.write("RIFF", 0); buf.writeUInt32LE(36 + N * 4, 4); buf.write("WAVEfmt ", 8);
  buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(2, 22);
  buf.writeUInt32LE(SR, 24); buf.writeUInt32LE(SR * 4, 28); buf.writeUInt16LE(4, 32); buf.writeUInt16LE(16, 34);
  buf.write("data", 36); buf.writeUInt32LE(N * 4, 40);
  for (let i = 0; i < N; i++) {
    const out = Math.min(1, (N - i) / (SR * 0.6));
    buf.writeInt16LE(Math.round(Math.tanh((L[i] + eL[i]) * 1.15) * 0.86 * out * 32767), 44 + i * 4);
    buf.writeInt16LE(Math.round(Math.tanh((R[i] + eR[i]) * 1.15) * 0.86 * out * 32767), 46 + i * 4);
  }
  return buf;
}
