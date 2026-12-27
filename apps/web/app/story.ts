// Everything that ties the page to the scroll position. One timeline, measured in
// pixels of scrolling, runs from the hero to the end of the /steer run. Between
// two scenes the flat rings lift into the 3D gimbal, turn over, and lock down as
// the rings of the next scene. The scenes themselves are timelines.ts.
import gsap from "gsap";
import { RUN } from "./SteerRun";
import * as scenes from "./scenes/timelines";
import { cross, land, pace } from "./sense";
import type { Cue } from "./sound";

export const $ = <T extends Element = HTMLElement>(sel: string, root: ParentNode = document) => root.querySelector<T>(sel)!;
export const $$ = <T extends Element = HTMLElement>(sel: string, root: ParentNode = document) =>
  Array.from(root.querySelectorAll<T>(sel));

/* ---------- the gimbal ---------- */

// The inner ring scaled to the radius of the permission ring, and of the wall.
const AS_GATE = 0.871;
const AS_WALL = 1.277;

const RAD = Math.PI / 180;
/** How far the Z follows a turn, in degrees. */
const SWAY = 42;

/** The mark as a live gyroscope. `flat` 0 is the logo's tilt; 1 is face-on, where
    its rings lie exactly on the rings the scenes draw. */
export function gimbal(cell: Element) {
  const [outer, mid, inner, core, tilt] = [".g-outer", ".g-mid", ".g-inner", ".g-core", ".g-tilt"].map((s) => $(s, cell));
  const css = getComputedStyle(cell);
  // Where it hangs, and how big, when it is not flat.
  const drop = parseFloat(css.getPropertyValue("--drop")) || 0;
  const grow = parseFloat(css.getPropertyValue("--grow")) || 0;
  const s = {
    t: 0, flat: 0, spin: 0, flick: 0,
    px: 0, py: 0, // lean towards the pointer
    rx: 0, ry: 0, rz: 0, z: 1, x: 0, y: 0, // the camera
    ik: AS_GATE, ix: 0, oa: 1, // what the inner and outer ring are when flat
    apart: 0, alpha: 1,
    // How far it is squeezed into the first screen, and by how much that is.
    fit: 0, eased: 1, small: 0, lift: 0,
  };
  let shown = 1;
  const render = () => {
    const up = 1 - s.flat;
    const a = s.apart;
    const fit = s.fit * s.eased;
    if (s.alpha !== shown) {
      shown = s.alpha;
      tilt.style.opacity = String(shown);
      tilt.style.visibility = shown ? "" : "hidden";
    }
    if (!shown) return;
    const f = (v: number) => v.toFixed(3);
    const x = s.py * up + s.rx;
    const y = s.px * up + s.ry;
    const [sx, cx, sy, cy, sz, cz] = [x, y, s.rz].flatMap((deg) => [Math.sin(deg * RAD), Math.cos(deg * RAD)]);
    // How much of a ring still shows when it is nearly side-on, given the direction
    // it faces: thinner than its own lines it would break up into dashes.
    const seen = (a: number, b: number, c: number) => gsap.utils.clamp(0, 1, Math.abs((a * sz + b * cz) * sx + (c * cy - (a * cz - b * sz) * sy) * cx) * 9 - 0.2);
    const ox = Math.sin(s.t * 0.5) * 16 * up + a * 74;
    const oy = Math.sin(s.t * 0.37) * 22 * up - a * 30;
    outer.style.transform = `rotateX(${f(ox)}deg) rotateY(${f(oy)}deg) scale(${f(1 - a * 0.12)})`;
    outer.style.opacity = f((s.oa + (1 - s.oa) * up) * seen(Math.sin(oy * RAD), -Math.sin(ox * RAD) * Math.cos(oy * RAD), Math.cos(ox * RAD) * Math.cos(oy * RAD)));
    // Lean, tilt, then spin in its own plane, like a flywheel. The two leans never
    // cross, so the rings never collapse into one another.
    const ring = (el: HTMLElement, lean: number, tip: number, spin: number, k: number, alpha: number) => {
      const edge = Math.sin(tip * RAD);
      el.style.transform = `rotate(${f(lean)}deg) rotateX(${f(tip)}deg) rotate(${f(spin)}deg) scale(${f(k)})`;
      el.style.opacity = f(alpha * seen(Math.sin(lean * RAD) * edge, -Math.cos(lean * RAD) * edge, Math.cos(tip * RAD)));
    };
    ring(mid, 34 + Math.sin(s.t * 0.33) * 16 - a * 80, (54 + Math.sin(s.t * 0.42) * 14) * up + a * 100, -s.t * 10 - s.spin - s.flick, 1 - a * 0.3, up);
    ring(inner, -26 + Math.sin(s.t * 0.27) * 14 + a * 70, (62 + Math.sin(s.t * 0.61) * 8) * up + s.ix - a * 140, s.t * 14 + s.spin + s.flick, 1 - s.flat * (1 - s.ik) - a * 0.45, 1);
    // The Z is the rotor: the rings turn right round it, it only sways. Side-on it
    // would show that it is a stack of flat layers. It sways about its own axes,
    // so the layers line up into straight sides.
    core.style.transform = `rotate(${f(-s.rz)}deg) rotateY(${f(-y)}deg) rotateX(${f(-x)}deg) rotate(${f(s.rz)}deg) rotateX(${f(sx * SWAY)}deg) rotateY(${f(sy * SWAY)}deg) scale(${f((1 - s.flat * 0.421) * (1 - a * 0.65))})`;
    const k = f((1 + grow * up) * s.z * (1 - s.small * fit));
    tilt.style.transform = `translate(${f(s.x)}px, ${f(s.y + drop * up - s.lift * fit)}px) scale3d(${k}, ${k}, ${k}) rotateX(${f(x)}deg) rotateY(${f(y)}deg) rotate(${f(s.rz)}deg)`;
  };
  // One long, linear clock. It is paused whenever the gimbal is out of view.
  const idle = gsap.to(s, { t: 3600, duration: 3600, ease: "none", onUpdate: render, paused: true });
  return { cell, s, idle, render, drop, grow };
}

/* ---------- /steer: the horizontal zone ---------- */

/** Vertical scrolling carries the agent along the turn. Times are em of track. */
function steerRun(root: Element): gsap.core.Timeline {
  const q = gsap.utils.selector(root);
  const view = $(".run-view", root);
  const wide = view.clientWidth / parseFloat(getComputedStyle(view).fontSize);
  const end = RUN.end - RUN.start;
  const bend = RUN.bend - RUN.start;
  const off = RUN.bend + RUN.drop - RUN.start;
  // Moving parts stay on layers of their own when a tween ends. Dropping them would
  // redraw the whole track in one frame.
  const tl = gsap.timeline({ paused: true, defaults: { ease: "none", force3D: true } });

  // The agent walks to about a third of the window, then the world moves.
  const hold = Math.max(0, wide * 0.36 - RUN.start);
  tl.fromTo(q(".run-pan"), { xPercent: 0 }, { xPercent: 100, duration: end - hold }, hold)
    .fromTo(q(".run-track"), { xPercent: 0 }, { xPercent: -100, duration: end - hold }, hold)
    .fromTo(q(".run-head"), { x: `${RUN.start}em` }, { x: `${RUN.end}em`, duration: end }, 0)
    .fromTo(q(".run-head"), { y: 0 }, { y: `${RUN.drop}em`, duration: RUN.drop }, bend)
    .fromTo(q(".run-head path"), { rotation: 0, svgOrigin: "0 0" }, { rotation: 45, duration: 1.5, yoyo: true, repeat: 1, repeatDelay: RUN.drop - 3 }, bend)
    .fromTo(q(".run-a"), { scaleX: 0 }, { scaleX: 1, duration: bend }, 0)
    .fromTo(q(".run-turn"), { scaleX: 0 }, { scaleX: 1, duration: off - bend }, bend)
    .fromTo(q(".run-b"), { scaleX: 0 }, { scaleX: 1, duration: end - off }, off)
    .fromTo(q(".run-plan"), { opacity: 0 }, { opacity: 1, duration: 6 }, 16)
    .to(q(".run-plan"), { opacity: 0.35, duration: 4 }, bend + 1)
    .fromTo(q(".run-strike"), { scaleX: 0 }, { scaleX: 1, duration: 5, stagger: 1.5 }, bend + 1);

  const typed = q(".steer-line .ch");
  const each = 20 / typed.length;
  tl.fromTo(typed, { opacity: 0 }, { opacity: 1, duration: 0.01, stagger: each }, 19)
    // The caret is 0.55em wide and a character 0.6em: percentages of itself.
    .fromTo(q(".tui-caret"), { xPercent: (-typed.length * 0.6 * 100) / 0.55 }, { xPercent: 0, duration: 20, ease: `steps(${typed.length})` }, 19);

  for (const step of $$(".run-step", root)) {
    const x = Number(step.dataset.x);
    const at = x - RUN.start;
    const is = (c: string) => step.classList.contains(c);
    if (is("word")) tl.fromTo(step, { opacity: 0, scale: 0.4 }, { opacity: 1, scale: 1, duration: 3, ease: "back.out(2)" }, at - 3);
    else if (is("old")) tl.fromTo(step, { opacity: 0 }, { opacity: 1, duration: 6 }, 18).to(step, { opacity: 0.5, duration: 4 }, bend + 1);
    else {
      // Seen coming, lit when the agent gets there. Nobody knows the new course
      // before the turn.
      const seen = Math.max(at - 17, at > off ? bend + 2 : 0);
      tl.fromTo(step, { opacity: 0 }, { opacity: 0.4, duration: 3 }, seen).to(step, { opacity: 1, duration: 2 }, at - 1.5);
    }
    // Text that is about to be cut by the window's edge has faded by then.
    const reach = (left: number) => hold + ((x - 0.4 - left) * (end - hold)) / (RUN.width - wide);
    if (reach(0.2) < end) tl.to(step, { opacity: 0, duration: reach(0.2) - reach(3) }, reach(3));
  }
  return tl;
}

const STEER: Cue[] = [
  [6, "click", 0.35, -0.3],
  [24, "click", 0.35, -0.2, 2],
  ...Array.from({ length: 8 }, (_, i): Cue => [19.5 + i * 2.5, "tick", 0.3, -0.4 + i * 0.08]),
  [RUN.bend - RUN.start, "bend", 1, -0.2, 0, 18],
  [RUN.bend + RUN.drop - RUN.start, "click", 0.4, -0.1, -5],
  [64 - RUN.start, "pluck", 0.35, 0, 0],
  [86 - RUN.start, "pluck", 0.35, 0.1, 4],
  [RUN.end - RUN.start - 0.5, "chime", 0.8, 0.4],
];
const HEARD: Record<string, Cue[]> = { ...scenes.CUES, steer: STEER };

/** Between the scenes, in pixels of scrolling: the gimbal lifts off, locks down as
    the next rings, and the marker reaches the scene. */
const between = (spots: Spot[]): Cue[] =>
  spots.flatMap(({ name, top, h, anchor }, i): Cue[] => [
    ...(i ? [[top + h * 0.12, "whoosh", 0.4, 0, -3] as const] : []),
    [top + h * (name === "steer" ? 0.93 : i ? 0.86 : 0.45), "impact", 0.45],
    [anchor, "click", 0.3, 0.8, 3],
  ]);

/* ---------- the story ---------- */

const BUILD: Record<string, (el: Element) => gsap.core.Timeline> = {
  rules: scenes.rules,
  gate: (el) => scenes.gateArrive(el, 0),
  wall: (el) => scenes.wall(el, "back.out(1.6)"),
  team: scenes.team,
  tools: scenes.tools,
  steer: steerRun,
};

/** What the gimbal's rings are in each scene, and how the camera gets there. All
    turns are cumulative, so scrolling back unwinds them. */
const ARRIVE: Record<string, { ring: { ik: number; oa: number }; turn: gsap.TweenVars; swing?: gsap.TweenVars }> = {
  // The whole mark turns once, like a coin.
  gate: { ring: { ik: AS_GATE, oa: 0.3 }, turn: { ry: 360, spin: 160 } },
  // The camera dives, and the gate's ring opens out into the wall.
  wall: { ring: { ik: AS_WALL, oa: 0 }, turn: { ix: 180, spin: 520 }, swing: { rx: -46, z: 1.1 } },
  // Head over heels.
  team: { ring: { ik: AS_WALL, oa: 0 }, turn: { rx: 360, spin: 700 } },
  // A cartwheel, and the wall closes back in to the gate. The Z looks the same
  // half a turn later.
  tools: { ring: { ik: AS_GATE, oa: 0 }, turn: { rz: 180, ix: 360, spin: 1000 }, swing: { ry: 412 } },
};

export type Spot = { el: HTMLElement; name: string; top: number; h: number; p: number; k: number; anchor: number };

/** Where every scene starts and how long it takes, read back from the CSS. */
export function survey(): Spot[] {
  return $$(".chapter").map((el) => {
    const css = getComputedStyle(el);
    const unit = $(".frame", el).offsetHeight / 100;
    const n = (v: string) => Number(css.getPropertyValue(v)) * unit;
    const top = el.getBoundingClientRect().top + window.scrollY;
    const [h, p, k] = [n("--h"), n("--p"), n("--k")];
    return { el, name: el.dataset.scene!, top, h, p, k, anchor: top + h + p + k * 0.4 };
  });
}

export function buildStory(spots: Spot[], rig: ReturnType<typeof gimbal>, safe: <T extends (...args: never[]) => unknown>(f: T) => T) {
  const s = rig.s;
  const hold = $(".rig-hold");
  const cell = $(".cell", hold);
  const tl = gsap.timeline({ paused: true, defaults: { ease: "none" } });
  const part = (el: Element, sel: string) => $$(sel, el);

  // Where the rolling ring has to end up, measured before anything is moved.
  const last = spots[spots.length - 1];
  const from = cell.getBoundingClientRect();
  const holdTop = hold.getBoundingClientRect().top - (parseFloat(getComputedStyle(hold).top) || 0);
  const view = $(".run-view", last.el);
  const em = parseFloat(getComputedStyle(view).fontSize);
  const to = view.getBoundingClientRect();
  const frameTop = $(".frame", last.el).getBoundingClientRect().top;
  const roll = {
    x: to.left + RUN.start * em - (from.left + from.width / 2),
    y: to.top - frameTop + RUN.laneA * em - (from.top - holdTop + from.height / 2),
    z: (2.76 * em) / (0.5625 * from.width),
  };

  // Perspective makes a turning ring up to 1.17 times as large. The camera only
  // comes as near as the window has room for.
  const y = from.top - holdTop;
  const margin = Math.min(from.left, window.innerWidth - from.right, y + rig.drop, window.innerHeight - y - from.height - rig.drop);
  const near = (1 + (2 * margin) / from.width) / (1.17 * (1 + rig.grow));

  // The hero's gimbal levels out as the words leave.
  const first = spots[0];
  tl.to(s, { flat: 1, spin: 60, duration: first.top + first.h * 0.45, ease: "power1.inOut" }, 0);

  // On a phone it hangs below the words, where the window would cut it. It starts
  // as large as the first screen allows and grows to full size with the scrolling.
  const under = parseFloat(getComputedStyle(hold).marginTop);
  const room = window.innerHeight - ($(".hero").getBoundingClientRect().bottom + window.scrollY + under) - 12;
  if (under && room > 60 && room < (hold.offsetHeight + cell.offsetHeight) / 2) {
    s.small = Math.max(0, 1 - room / cell.offsetHeight);
    s.lift = (hold.offsetHeight - room) / 2;
    tl.fromTo(s, { fit: 1 }, { fit: 0, duration: hold.offsetHeight }, 0);
  }

  // A scene is built when it is first needed, or earlier while the page is idle.
  const scene = spots.map((spot) => ({ v: 0, at: -1, tl: undefined as gsap.core.Timeline | undefined, spot }));
  const build = safe((i: number) => (scene[i].tl ??= BUILD[scene[i].spot.name](scene[i].spot.el)));

  // The full length first: the tweens of each scene are added a moment later.
  const total = last.top + last.h + last.p + last.k;
  tl.to({}, { duration: 0.001 }, total - 0.001);

  let added = 0;
  const addNext = safe(() => {
    if (added === spots.length) return false;
    const i = added++;
    const { el, name, top, h, p } = spots[i];
    const words = part(el, ".words");
    const art = part(el, ".stage > .art");
    const panel = part(el, ".stage > .panel");
    const before = spots[i - 1]?.el;
    const at = (k: number) => top + h * k;

    if (before) {
      tl.to(part(before, ".words"), { opacity: 0, yPercent: -45, duration: h * 0.3 }, at(0))
        .to(part(before, ".stage > .panel"), { opacity: 0, duration: h * 0.22 }, at(0))
        .to(s, { alpha: 1, duration: h * 0.07 }, at(0.02))
        .to(part(before, ".stage > .art"), { opacity: 0, duration: h * 0.1 }, at(0.06));
    }
    if (name !== "steer") {
      tl.fromTo(words, { opacity: 0, yPercent: 60 }, { opacity: 1, yPercent: 0, duration: h * 0.35, ease: "power2.out" }, at(0.62));
      const settle = before ? 0.88 : 0.55;
      tl.fromTo(art, { opacity: 0 }, { opacity: 1, duration: h * 0.06 }, at(settle)).to(s, { alpha: 0, duration: h * 0.1 }, at(settle + 0.02));
      // The approval arrives with the call. Every other panel is there first.
      const gate = name === "gate";
      tl.fromTo(panel, { opacity: 0, y: gate ? 14 : 0 }, { opacity: 1, y: 0, duration: gate ? p * 0.25 : h * 0.2 }, gate ? at(1) + p * 0.72 : at(0.8));
    }

    const how = ARRIVE[name];
    if (how) {
      tl.to(s, { flat: 0, duration: h * 0.36, ease: "sine.inOut" }, at(0.1))
        .set(s, how.ring, at(0.47))
        .to(s, { flat: 1, duration: h * 0.36, ease: "sine.inOut" }, at(0.5))
        .to(s, { ...how.turn, duration: h * 0.76, ease: "sine.inOut" }, at(0.1));
      const swing: gsap.TweenVars = { ...how.swing, z: Math.min(near, Number(how.swing?.z ?? 1)) };
      const home = Object.fromEntries(Object.keys(swing).map((key) => [key, key === "z" ? 1 : key === "ry" ? 360 : 0]));
      tl.to(s, { ...swing, duration: h * 0.38, ease: "sine.inOut" }, at(0.1)).to(s, { ...home, duration: h * 0.38, ease: "sine.inOut" }, at(0.48));
    }

    if (name === "steer") {
      // The ring drops onto its rim and rolls sideways into the terminal.
      const head = part(el, ".run-head");
      tl.fromTo(words, { opacity: 0 }, { opacity: 1, duration: h * 0.25 }, at(0.4))
        .fromTo(part(el, ".run"), { opacity: 0, y: 40 }, { opacity: 1, y: 0, duration: h * 0.28, ease: "power2.out" }, at(0.58))
        // Not before the ring has rolled past.
        .fromTo(part(el, ".run-ask"), { opacity: 0 }, { opacity: 1, duration: h * 0.1 }, at(0.9))
        .fromTo(head, { opacity: 0 }, { opacity: 1, duration: h * 0.03 }, at(0.92))
        .to(s, { x: roll.x, z: roll.z, spin: 1000 - 620, duration: h * 0.78, ease: "power2.inOut" }, at(0.12))
        .to(s, { y: roll.y, duration: h * 0.78, ease: "power2.in" }, at(0.12))
        .to(s, { alpha: 0, duration: h * 0.04 }, at(0.95));
    }
    tl.fromTo(scene[i], { v: 0 }, { v: 1, duration: p, immediateRender: false }, at(1));
    return true;
  });

  const steps = between(spots);
  const page = window.innerHeight;
  let was = tl.time();
  const update = () => {
    rig.render();
    const now = tl.time();
    pace(now, page, total);
    cross(steps, was, now);
    was = now;
    scene.forEach((c, i) => {
      const { top, h, p, k } = c.spot;
      // Near enough to be seen soon: rewind it before it is.
      if (!c.tl && now > top - h && now < top + h * 2 + p + k) build(i);
      if (!c.tl || c.at === c.v) return;
      const long = c.tl.duration();
      if (c.at >= 0) cross(HEARD[c.spot.name], c.at * long, c.v * long);
      c.tl.time((c.at = c.v) * long);
    });
  };
  tl.eventCallback("onUpdate", update);
  /** The scrolling has come to rest. */
  const rest = () => land(tl.time() < total - page * 0.1);
  return { tl, total, scene, addNext, build, update, rest };
}
