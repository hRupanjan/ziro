// The page's voices, computed like the launch film's: sine waves, filtered noise
// from a seeded generator, and envelopes. No recordings. Loaded by sense.ts after
// the reader's first click, tap or key.
export type Voice = "tick" | "click" | "thud" | "pluck" | "whoosh" | "chime" | "impact" | "bend";

/** One moment of a timeline that can be heard: when it happens on that timeline,
    with which voice, how strongly (0 to 1), from which side (-1 to 1), how many
    semitones higher, and for the few strong ones a pulse on the phone (ms). */
export type Cue = readonly [at: number, voice: Voice, strength: number, pan?: number, up?: number, buzz?: number];

const SR = 32000;
const TAU = Math.PI * 2;
const { sin, exp, min, PI } = Math;
// The overtones are gone after half a second, so they are not computed any more.
const string = (f: number, t: number) =>
  (sin(TAU * f * t) + (t > 0.5 ? 0 : 0.35 * sin(TAU * 2 * f * t) * exp(-t * 9) + 0.12 * sin(TAU * 3 * f * t) * exp(-t * 16))) * exp(-t * 6);

/** Length in seconds, and what builds the signal from a source of noise. */
const VOICES: Record<Voice, [number, (rnd: () => number) => (t: number) => number]> = {
  tick: [0.05, (rnd) => { let last = 0; return (t) => { const n = rnd(); const hp = n - last; last = n; return hp * exp(-t * 130); }; }],
  click: [0.06, (rnd) => (t) => rnd() * 0.4 * exp(-t * 260) + sin(TAU * 1100 * t) * exp(-t * 110)],
  // The overtone keeps it audible on speakers that have no bass.
  thud: [0.24, (rnd) => { let a = 0; return (t) => { a += 0.2 * (rnd() - a); const p = 90 * t + 1.1 * (1 - exp(-t * 60)); return (sin(TAU * p) + 0.4 * sin(TAU * 2 * p)) * exp(-t * 18) + a * exp(-t * 60); }; }],
  pluck: [0.6, () => (t) => string(523.25, t)],
  whoosh: [0.5, (rnd) => { let a = 0, b = 0; return (t) => { const u = t / 0.5; const k = 0.03 + 0.35 * u * u; a += k * (rnd() - a); b += k * (a - b); return (a - b) * sin(PI * u); }; }],
  chime: [1.1, () => (t) => [523.25, 659.25, 783.99].reduce((v, f, i) => (t < i * 0.09 ? v : v + string(f, t - i * 0.09)), 0)],
  impact: [0.9, (rnd) => { let a = 0; return (t) => { a += 0.12 * (rnd() - a); const p = 58 * t + 1.6 * (1 - exp(-t * 22)); return (sin(TAU * p) + 0.3 * sin(TAU * 2 * p)) * exp(-t * 5) + 1.2 * a * exp(-t * 16); }; }],
  // A string pulled onto a new note: it holds, slides up a fifth, and rings there.
  bend: [0.8, () => { let p = 0; return (t) => { const u = min(1, t / 0.3); p += (293.66 * 1.5 ** (u * u * (3 - 2 * u))) / SR; return (sin(TAU * p) + 0.4 * sin(TAU * 2 * p) * exp(-t * 4)) * min(1, t * 40) * exp(-t * 3.6); }; }],
};
const NAMES = Object.keys(VOICES) as Voice[];
const SHORT = new Set<Voice>(["tick", "click", "thud"]);
const TUNED = new Set<Voice>(["pluck", "chime", "bend"]);
/** How long the swell of a rewound voice takes. */
const REWIND = 0.35;

/** A voice as samples, peaking at 0.8. `back` is its opening played backwards. */
export function render(voice: Voice, back = false): Float32Array<ArrayBuffer> {
  let seed = 20261226;
  const [len, make] = VOICES[voice];
  const f = make(() => (seed = (seed * 1664525 + 1013904223) >>> 0) / 2147483648 - 1);
  const n = Math.round((back ? REWIND : len) * SR);
  let out = Float32Array.from({ length: n }, (_, i) => f(i / SR) * min(1, i / 48, (n - i) / 480));
  if (back) out = out.reverse().map((v, i) => v * min(1, i / (0.6 * n)));
  const peak = out.reduce((m, v) => Math.max(m, Math.abs(v)), 0);
  return out.map((v) => (v * 0.8) / peak);
}

/** Where every voice goes: a limiter, a short dark echo, and a low master level. */
export function wire(ctx: BaseAudioContext) {
  // Low enough that one voice passes as it is, and only a crowd is held down.
  const limit = new DynamicsCompressorNode(ctx, { threshold: -8, knee: 3, ratio: 20, attack: 0.002, release: 0.12 });
  const dry = new GainNode(ctx, { gain: 0.45 });
  const wet = new GainNode(ctx, { gain: 0.14 });
  const delay = new DelayNode(ctx, { delayTime: 0.17 });
  const dark = new BiquadFilterNode(ctx, { type: "lowpass", frequency: 1600 });
  const again = new GainNode(ctx, { gain: 0.3 });
  wet.connect(delay).connect(dark).connect(limit);
  dark.connect(again).connect(delay);
  const out = new GainNode(ctx, { gain: 0.4 });
  dry.connect(limit).connect(out).connect(ctx.destination);
  return { dry, wet, out };
}

const MOST = 8; // voices at the same time
const PER_SECOND = 10; // of which weak ones may take 7
// Two of the same are never quite alike, and always unalike in the same way.
const DRIFT = [0, 0.7, -0.5, 1.1, -0.9, 0.3, -0.2];

export function desk(ctx: AudioContext) {
  const made = new Map<string, AudioBuffer>();
  const buffer = (voice: Voice, back: boolean) => {
    const key = voice + back;
    let b = made.get(key);
    if (!b) {
      const data = render(voice, back);
      b = ctx.createBuffer(1, data.length, SR);
      b.copyToChannel(data, 0);
      made.set(key, b);
    }
    return b;
  };
  // Made ahead in small pieces, so that no sound costs a frame.
  const ahead = NAMES.flatMap((v): [Voice, boolean][] => (SHORT.has(v) ? [[v, false]] : [[v, false], [v, true]]));
  const prepare = () => {
    const next = ahead.pop();
    if (next) buffer(...next), setTimeout(prepare, 40);
  };
  prepare();

  let bus = wire(ctx);
  const playing = new Set<AudioBufferSourceNode>();
  let recent: number[] = [];
  let count = 0;
  let buzzed = 0;
  let swept = 0;

  return {
    /** Play what one frame has crossed: the strongest two of it, if there is room. */
    play(cues: readonly Cue[], back: boolean) {
      const now = performance.now();
      recent = recent.filter((t) => now - t < 1000);
      [...cues].sort((a, b) => b[2] - a[2]).slice(0, 2).forEach(([, voice, strength, pan = 0, up = 0, buzz = 0], i) => {
        const strong = strength >= 0.5;
        if (playing.size >= MOST || recent.length >= (strong ? PER_SECOND : 7)) return;
        if (!strong && now - (recent.at(-1) ?? 0) < 45) return;
        if (voice === "whoosh") {
          if (now - swept < 450) return; // one gust at a time
          swept = now;
        }
        recent.push(now);
        const drift = DRIFT[count++ % DRIFT.length];
        const src = ctx.createBufferSource();
        src.buffer = buffer(voice, back && !SHORT.has(voice));
        // Going back is softer and lower; whatever rings, swells up instead.
        src.detune.value = 100 * (up + drift * (TUNED.has(voice) ? 0.06 : 1) - (back ? 4 : 0));
        const level = new GainNode(ctx, { gain: strength * (back ? 0.5 : 1) * (1 + drift * 0.08) });
        const side = new StereoPannerNode(ctx, { pan: pan * 0.7 });
        src.connect(level).connect(side).connect(bus.dry);
        if (voice !== "tick" && voice !== "whoosh") side.connect(bus.wet);
        playing.add(src);
        src.onended = () => {
          playing.delete(src);
          side.disconnect();
        };
        src.start(ctx.currentTime + i * 0.03);
        if (buzz && !back && now - buzzed > 150) {
          buzzed = now;
          navigator.vibrate?.(buzz);
        }
      });
    },
    /** Silence, now, the echo included. */
    stop() {
      bus.out.disconnect();
      for (const src of playing) src.stop();
      playing.clear();
      navigator.vibrate?.(0);
      bus = wire(ctx);
    },
  };
}
export type Desk = ReturnType<typeof desk>;
