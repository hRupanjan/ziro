// Whether the page may be heard and felt, and when. Browsers allow sound only
// after a click, a tap or a key (scrolling is none of these), so nothing is
// downloaded or created before that. The voices are in sound.ts, the moments
// next to the timelines they belong to.
import type { Cue, Desk } from "./sound";

const KEY = "ziro-sound";
const stored = () => {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null; // blocked: sound is simply on again next time
  }
};

let want = stored() !== "off";
let live = false; // motion is on
let ctx: AudioContext | undefined;
let desk: Desk | undefined;
const listeners = new Set<() => void>();
const changed = () => listeners.forEach((f) => f());

export const able = () => "AudioContext" in window;
export const subscribe = (f: () => void) => {
  listeners.add(f);
  return () => void listeners.delete(f);
};
/** "waiting" is on, but the browser has not allowed it yet. */
export const sound = () => (!want ? "off" : desk && ctx?.state === "running" ? "on" : "waiting");

function hush() {
  try {
    desk?.stop();
    if (ctx?.state === "running") ctx.suspend().catch(() => {});
  } catch {}
}

/** The page never depends on sound: if anything about it fails, it is off. */
function fail() {
  hush();
  ctx?.close().catch(() => {});
  want = false;
  ctx = desk = undefined;
  changed();
}

/** Called from inside a click, tap or key press, which is what unlocks it. */
async function start(answer = false) {
  try {
    if (!ctx) {
      ctx = new AudioContext();
      ctx.onstatechange = changed;
    }
    const mine = ctx;
    const [voices] = await Promise.all([import("./sound"), mine.resume()]);
    if (mine !== ctx) return;
    desk ??= voices.desk(mine);
    if (!live || !want || document.hidden) return hush();
    changed();
    if (answer) desk.play([[0, "chime", 0.5]], false);
  } catch {
    fail();
  }
}

export function toggle() {
  want = sound() !== "on";
  try {
    if (want) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, "off");
  } catch {}
  if (want) void start(true);
  else hush();
  changed();
}

/** Turn the whole thing on for as long as motion is on. */
export function awake() {
  live = true;
  const gesture = (e: Event) => {
    if (!want || sound() === "on" || navigator.userActivation?.isActive === false) return;
    // Its own button answers for itself.
    if (!(e.target as Element).closest?.(".sound-toggle")) void start();
  };
  const seen = () => {
    if (document.hidden) hush();
    else if (want && ctx) void start();
  };
  const types = ["pointerup", "touchend", "keydown"];
  for (const t of types) document.addEventListener(t, gesture, { capture: true, passive: true });
  document.addEventListener("visibilitychange", seen);
  if (want && ctx) void start(); // motion is back on
  return () => {
    live = false;
    hush();
    for (const t of types) document.removeEventListener(t, gesture, { capture: true });
    document.removeEventListener("visibilitychange", seen);
  };
}

/* ---------- when a moment is heard ---------- */

let mute = 0;
/** Things are only being put in their places: a load, a resize, a restored scroll.
    Counted from the first frame after it, however long the work takes. */
export function placing() {
  mute = Infinity;
  requestAnimationFrame(() => requestAnimationFrame(() => (mute = performance.now() + 450)));
}

export function play(cues: readonly Cue[], back = false) {
  if (!desk || !live || !want || !cues.length || ctx?.state !== "running" || document.hidden || performance.now() < mute) return;
  const film = document.querySelector("video");
  if (film && !film.paused && !film.muted && film.volume) return;
  try {
    desk.play(cues, back);
  } catch {
    fail();
  }
}

let flying = false;
let since = 0; // took off
let calm = 0; // just landed
let was = 0;
let clock = 0;

/** Play whatever a timeline crossed on its way from `a` to `b`. In a flight only
    the place it ends in is `always` heard. */
export function cross(cues: readonly Cue[], a: number, b: number, always = false) {
  if (!desk || a === b || (!always && (flying || performance.now() < calm))) return;
  const lo = Math.min(a, b);
  const hi = Math.max(a, b);
  play(cues.filter(([at]) => at > lo && at <= hi), b < a);
}

/** A flight: one whoosh, silence on the way, and the arrival. */
export function fly(back: boolean) {
  if (flying) return;
  flying = true;
  since = performance.now();
  play([[0, "whoosh", 0.7]], back);
}

/** Beyond the end of the story there is no scene to arrive at. */
export function land(arrived: boolean) {
  const t = performance.now();
  if (!flying || t - since < 150) return; // not on the first step
  flying = false;
  calm = t + 300;
  if (arrived) play([[0, "impact", 0.6]]);
}

/** Follows the story in pixels. Faster than anyone can watch is a flight. */
export function pace(y: number, page: number, end: number) {
  const t = performance.now();
  const step = t - clock;
  if (y === was || step < 8) return; // the same frame again
  // After a rest the first step has no length of its own: call it two frames.
  const speed = (Math.abs(y - was) / Math.min(34, step) / page) * 1000;
  if (speed > 6) fly(y < was);
  else if (speed < 0.4) land(y < end - page * 0.1);
  was = y;
  clock = t;
}
