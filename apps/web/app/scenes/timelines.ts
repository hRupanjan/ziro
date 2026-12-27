// One function per scene. Each takes the scene's root element, rewinds the
// finished artwork to its first frame, and returns a PAUSED timeline that ends
// exactly on the markup art.tsx renders. Nothing here reads layout, a clock or a
// random number. The page ties a scene to the scroll position and the video seeks
// it; the few parameters are for motion that only makes sense on a clock.
//
// After each timeline comes the list of its moments that can be heard, in its own
// seconds. The page plays them as it passes them (sense.ts); the video has its own
// soundtrack. When a tween moves, its cue has to move too.
import gsap from "gsap";
import type { Cue } from "../sound";
import { CX, CY, GATE, WALL } from "./geometry";

type Tl = gsap.core.Timeline;
export type Choice = "allow" | "allow_session" | "allow_always" | "deny";

const O = `${CX} ${CY}`;
const pick = (root: Element) => gsap.utils.selector(root);
const paused = () => gsap.timeline({ paused: true, defaults: { ease: "power3.out" } });

const type = (tl: Tl, chars: Element[], at: number | string, each = 0.026) =>
  tl.to(chars, { opacity: 1, duration: 0.01, ease: "none", stagger: each }, at);

/** Ring segments land one after another, clockwise from the top. */
function drawRing(tl: Tl, segs: Element[], at: number | string, span: number) {
  tl.to(segs, { opacity: 1, scale: 1, duration: 0.5, ease: "back.out(2.2)", stagger: span / segs.length }, at);
}

const beat = (tl: Tl, core: Element[], at: number | string) =>
  tl.to(core, { scale: 1.09, duration: 0.12, ease: "power2.out", yoyo: true, repeat: 1, svgOrigin: O }, at);

/* ---------- 1. rules ---------- */

export function rules(root: Element): Tl {
  const q = pick(root);
  const gate = gsap.utils.toArray<Element>(q(".leaf-r .seg, .ring-gate > .seg, .leaf-l .seg"));
  const wall = q(".ring-wall .seg");
  gsap.set([gate, wall], { opacity: 0, scale: 1.14, svgOrigin: O });
  gsap.set(q(".ch, .yl-shell"), { opacity: 0 });
  const tl = paused();
  type(tl, q(".ask .ch"), 0.35);
  drawRing(tl, gate, 1.1, 0.6);
  beat(tl, q(".core"), 1.75);
  tl.to(q(".yl-shell"), { opacity: 1, duration: 0.15 }, 2.05);
  type(tl, q(".box .ch"), 2.3, 0.04);
  drawRing(tl, wall, 2.75, 0.7);
  beat(tl, q(".core"), 3.5);
  return tl;
}

const RULES: Cue[] = [
  ...[0.35, 0.6, 0.85, 1.05].map((t, i): Cue => [t, "tick", 0.3, -0.3 + i * 0.2]),
  // The segments go round, and rise until the ring is whole.
  ...[1.25, 1.37, 1.49, 1.61, 1.73].map((t, i): Cue => [t, "click", 0.28, Math.sin((i + 0.5) * 1.26) * 0.7, i * 2]),
  [1.95, "pluck", 0.5],
  ...[2.3, 2.55].map((t): Cue => [t, "tick", 0.3]),
  ...[2.95, 3.09, 3.23, 3.37].map((t, i): Cue => [t, "click", 0.32, Math.sin((i + 0.5) * 1.57) * 0.8, i * 2 - 9]),
  [3.7, "thud", 0.7],
];

/* ---------- 2. gate ---------- */

const CALL_WAIT = 80; // how far below its resting place the call is held

/** The call leaves the agent and is stopped. Ends waiting. With no `pulses` it
    waits quietly, without the rattle and the breathing light, and the approval
    panel is left to the caller. */
export function gateArrive(root: Element, pulses = 3): Tl {
  const q = pick(root);
  gsap.set(q(".call"), { y: CY - 72, scale: 0.2, opacity: 0, transformOrigin: "50% 50%" });
  gsap.set(q(".call-go"), { opacity: 0 });
  gsap.set(q(".leaf"), { rotation: 0, svgOrigin: O });
  gsap.set(q(".gate-halo"), { opacity: 0 });
  const tl = paused();
  beat(tl, q(".core"), 0.1);
  tl.to(q(".call"), { opacity: 1, scale: 1, duration: 0.35 }, 0.2)
    .to(q(".call"), { y: CALL_WAIT, duration: 0.55, ease: "power3.in" }, 0.25)
    .to(q(".call"), { y: CALL_WAIT + 16, duration: 0.14, ease: "power2.out", yoyo: true, repeat: 1 }, 0.8)
    .to(q(".gate-halo"), { opacity: 1, duration: 0.2 }, 0.8);
  if (pulses) {
    gsap.set(q(".panel"), { opacity: 0, y: 14 });
    tl.to(q(".panel"), { opacity: 1, y: 0, duration: 0.4 }, 0.95)
      .to(q(".leaf-r"), { rotation: 1.6, duration: 0.07, yoyo: true, repeat: 3, ease: "none" }, 0.8)
      .to(q(".leaf-l"), { rotation: -1.6, duration: 0.07, yoyo: true, repeat: 3, ease: "none" }, 0.8)
      .to(q(".gate-halo"), { opacity: 0.25, duration: 0.6, ease: "sine.inOut", yoyo: true, repeat: pulses * 2 - 1 }, 1.2);
  }
  return tl;
}

const GATE_ARRIVE: Cue[] = [
  [0.27, "whoosh", 0.3],
  [0.8, "thud", 0.8, 0, 0, 12],
  [0.94, "click", 0.35, 0, -12],
];

/** What happens next, continuing from the end of gateArrive. */
export function gateDecide(root: Element, choice: Choice): Tl {
  const q = pick(root);
  const tl = paused();
  tl.to(q(".gate-halo"), { opacity: 0, duration: 0.15 }, 0);
  if (choice === "deny") {
    tl.to(q(".call"), { y: CALL_WAIT + 40, duration: 0.18, ease: "power2.out" }, 0)
      .to(q(".call"), { y: CY - 72, scale: 0.2, opacity: 0, duration: 0.5, ease: "power2.in" }, 0.18);
    return tl;
  }
  tl.to(q(".leaf-r"), { rotation: 25, duration: 0.4, ease: "power3.inOut" }, 0)
    .to(q(".leaf-l"), { rotation: -25, duration: 0.4, ease: "power3.inOut" }, 0)
    .to(q(".call-go"), { opacity: 1, duration: 0.2 }, 0.2)
    .to(q(".call"), { y: 0, duration: 0.6, ease: "power3.inOut" }, 0.22);
  // Once means once: the ring closes behind the call. The other two leave it open.
  if (choice === "allow") tl.to(q(".leaf"), { rotation: 0, duration: 0.45, ease: "back.out(1.6)" }, 0.95);
  return tl;
}

const OPEN: Cue[] = [[0.01, "click", 0.5, 0, 0, 10], [0.12, "whoosh", 0.35], [0.62, "chime", 0.6]];
export const ANSWERS: Record<Choice, Cue[]> = {
  allow: [...OPEN, [1.2, "click", 0.5, 0, -12]],
  allow_session: OPEN,
  allow_always: OPEN,
  deny: [[0.01, "thud", 0.9, 0, -3, 18], [0.16, "thud", 0.5, 0, -8]],
};

/* ---------- 3. wall ---------- */

export function wall(root: Element, settle = "elastic.out(1, 0.55)"): Tl {
  const q = pick(root);
  const rows = q(".log");
  const outs = q(".log-out");
  gsap.set(rows, { opacity: 0 });
  gsap.set(outs, { opacity: 0 });
  gsap.set(q(".landed"), { scale: 0.2, y: -188, opacity: 0, transformOrigin: "50% 50%" });
  gsap.set(q(".trail, .hit, .ripple"), { opacity: 0 });

  const tl = paused();
  tl.to(rows[0], { opacity: 1, duration: 0.2 }, 0.2);
  beat(tl, q(".core"), 0.4);
  tl.to(q(".landed"), { opacity: 1, scale: 1, duration: 0.25 }, 0.5)
    .to(q(".landed"), { y: 0, duration: 0.6, ease: "back.out(1.5)" }, 0.55)
    .to(q(".trail-ok"), { opacity: 1, duration: 0.3 }, 0.8)
    .to(outs[0], { opacity: 1, duration: 0.2 }, 0.95);

  ([["shot-a", -45, 1.5], ["shot-b", -135, 2.5]] as const).forEach(([name, deg, t], i) => {
    const s = pick(q(`.${name}`)[0]);
    const a = (deg * Math.PI) / 180;
    const along = (r: number) => ({ x: Math.cos(a) * (r - (WALL - 74)), y: Math.sin(a) * (r - (WALL - 74)) });
    gsap.set(s(".bullet"), { ...along(40), opacity: 0 });
    gsap.set(s(".bullet path"), { opacity: 0 });
    gsap.set(s(".ripple"), { scale: 1, svgOrigin: O });
    tl.to(rows[i + 1], { opacity: 1, duration: 0.2 }, t);
    beat(tl, q(".core"), t + 0.15);
    tl.to(s(".bullet"), { opacity: 1, duration: 0.1 }, t + 0.2)
      .to(s(".bullet"), { ...along(WALL - 22), duration: 0.32, ease: "power2.in" }, t + 0.22)
      .to(s(".trail"), { opacity: 1, duration: 0.2 }, t + 0.4)
      .to(s(".hit"), { opacity: 1, duration: 0.05 }, t + 0.54)
      .to(s(".bullet path"), { opacity: 1, duration: 0.1 }, t + 0.54)
      .to(s(".bullet"), { x: 0, y: 0, duration: 0.6, ease: settle }, t + 0.54)
      .fromTo(s(".ripple"), { opacity: 0.9, scale: 1 }, { opacity: 0, scale: 0.74, duration: 0.6, ease: "power2.out", immediateRender: false }, t + 0.54)
      .to(outs[i + 1], { opacity: 1, duration: 0.2 }, t + 0.6);
  });
  return tl;
}

const WALL_CUES: Cue[] = [
  [0.5, "tick", 0.3],
  [0.92, "pluck", 0.4, 0, -12], // lands softly, inside
  ...([[0.6, 1.5], [-0.6, 2.5]] as const).flatMap(([pan, t], i): Cue[] => [
    [t + 0.22, "whoosh", 0.3, pan / 2],
    [t + 0.54, "thud", 1, pan, -i, 14],
  ]),
];

/* ---------- 4. team ---------- */

export function team(root: Element): Tl {
  const q = pick(root);
  const helpers = q(".helper");
  const rows = q(".log");
  const outs = q(".log-out");
  gsap.set([rows, outs], { opacity: 0 });
  gsap.set(q(".helper-body"), { scale: 0, transformOrigin: "50% 50%" });
  gsap.set(q(".helper-done, .helper-spin, .job"), { opacity: 0 });
  gsap.set(q(".tether"), { opacity: 0 });

  const tl = paused();
  tl.to(rows[0], { opacity: 1, duration: 0.2 }, 0.15);
  beat(tl, q(".core"), 0.4);
  const back = [2.5, 1.9, 3.0]; // they finish when they finish, not in order
  helpers.forEach((h, i) => {
    const s = pick(h);
    const a = (Number(h.getAttribute("data-deg")) * Math.PI) / 180;
    const to = (r: number) => ({ x: Math.cos(a) * r, y: Math.sin(a) * r });
    const t = 0.5 + i * 0.12;
    gsap.set(s(".job"), to(50));
    tl.to(s(".job"), { opacity: 1, duration: 0.05 }, t)
      .to(s(".job"), { ...to(116), duration: 0.35, ease: "power2.in" }, t)
      .to(s(".job"), { opacity: 0, duration: 0.05 }, t + 0.34)
      .to(s(".tether"), { opacity: 1, duration: 0.2 }, t + 0.25)
      .to(s(".helper-body"), { scale: 1, duration: 0.55, ease: "back.out(1.7)" }, t + 0.32)
      .to(rows[i + 1], { opacity: 1, duration: 0.2 }, t + 0.4)
      .to(s(".helper-spin"), { opacity: 1, duration: 0.15 }, t + 0.5)
      .to(s(".helper-spin"), { rotation: (back[i] - t) * 300, svgOrigin: "0 0", duration: back[i] - t - 0.45, ease: "none" }, t + 0.45)
      .to(s(".helper-spin"), { opacity: 0, duration: 0.15 }, back[i])
      .to(s(".helper-done"), { opacity: 1, duration: 0.15 }, back[i])
      .to(outs[i], { opacity: 1, duration: 0.2 }, back[i] + 0.1)
      .set(s(".job"), to(116), back[i] + 0.1)
      .to(s(".job"), { opacity: 1, duration: 0.05 }, back[i] + 0.1)
      .to(s(".job"), { ...to(46), duration: 0.35, ease: "power2.in" }, back[i] + 0.12)
      .to(s(".job"), { opacity: 0, duration: 0.05 }, back[i] + 0.46);
    beat(tl, q(".core"), back[i] + 0.47);
  });
  return tl;
}

const TEAM: Cue[] = ([[0, 2.5], [0.7, 1.9], [-0.7, 3.0]] as const).flatMap(([pan, back], i): Cue[] => {
  const t = 0.5 + i * 0.12;
  return [
    [t, "tick", 0.35, pan / 2], // off it goes
    [t + 0.52, "click", 0.45, pan, i * 2 - 7], // in its place
    [back, "pluck", 0.35, pan, [4, 0, 7][i]], // done
    [back + 0.46, "thud", 0.45, pan / 3, 5], // and home
  ];
});

/* ---------- 5. tools ---------- */

export function tools(root: Element): Tl {
  const q = pick(root);
  const rows = q(".log");
  gsap.set(rows, { opacity: 0 });
  gsap.set(q(".pick-a-hole, .pick-b-hole"), { opacity: 0 });
  gsap.set(q(".sweep"), { opacity: 0, rotation: -150, svgOrigin: O });

  const tl = paused();
  tl.to(rows[0], { opacity: 1, duration: 0.2 }, 0.15);
  beat(tl, q(".core"), 0.3);
  // The search passes over everything once; each tool blinks as it is considered.
  tl.to(q(".sweep"), { opacity: 1, duration: 0.2 }, 0.4)
    .to(q(".sweep"), { rotation: 210, duration: 1.5, ease: "none" }, 0.4)
    .to(q(".sweep"), { opacity: 0, duration: 0.25 }, 1.7);
  q(".tool").forEach((dot) => {
    const deg = Number(dot.getAttribute("data-deg"));
    const t = 0.4 + (((deg + 150) % 360) / 360) * 1.5;
    tl.fromTo(dot, { opacity: 0.28 }, { opacity: 1, duration: 0.08, yoyo: true, repeat: 1, repeatDelay: 0.05, ease: "none", immediateRender: false }, t);
  });
  tl.to(rows[1], { opacity: 1, duration: 0.2 }, 2.05);
  // Offsets from docking place to where each tool was waiting in the field.
  ([["pick-a", 330, -40, -28], ["pick-b", 330, 142, 152]] as const).forEach(([name, r, from, home], i) => {
    const f = (from * Math.PI) / 180;
    const h = (home * Math.PI) / 180;
    const chip = q(`.${name}`);
    gsap.set(chip, {
      x: r * Math.cos(f) - GATE * Math.cos(h),
      y: r * Math.sin(f) - GATE * Math.sin(h),
      scale: 0.12,
      opacity: 0,
      transformOrigin: "50% 50%",
    });
    const t = 2.05 + i * 0.22;
    tl.to(q(`.${name}-hole`), { opacity: 1, duration: 0.15 }, t)
      .to(chip, { opacity: 1, duration: 0.1 }, t)
      .to(chip, { scale: 1, duration: 0.7, ease: "power3.inOut" }, t)
      .to(chip, { x: 0, y: 0, duration: 0.8, ease: "back.inOut(1.2)" }, t);
  });
  beat(tl, q(".core"), 2.95);
  return tl;
}

const TOOLS: Cue[] = [
  [0.4, "whoosh", 0.35, -0.5, -7],
  ...[0.6, 0.85, 1.1, 1.35, 1.6].map((t): Cue => [t, "tick", 0.3, Math.cos((((t - 0.4) / 1.5) * 360 - 150) * (Math.PI / 180)) * 0.9]),
  [2.05, "tick", 0.35, -0.5],
  [2.27, "tick", 0.35, 0.5],
  [2.72, "thud", 0.7, -0.4, 3, 12],
  [2.95, "thud", 0.7, 0.4, 5, 12],
  [3.05, "pluck", 0.4, 0, 7],
];

/** What the page can hear of its scenes. /steer is a scene of its own there. */
export const CUES: Record<string, Cue[]> = { rules: RULES, gate: GATE_ARRIVE, wall: WALL_CUES, team: TEAM, tools: TOOLS };

/* ---------- 6. steer ---------- */

export function steer(root: Element): Tl {
  const q = pick(root);
  const [r1, r2] = q(".la:not(.ghost)");
  const ghosts = q(".ghost");
  const after = q(".lb");
  gsap.set(q(".rail-a, .rail-ghost, .rail-b"), { scaleY: 0, transformOrigin: "50% 0%" });
  gsap.set([r1, r2, ghosts, q(".rail-bend")], { opacity: 0 });
  gsap.set(after, { opacity: 0, x: -34 });
  gsap.set(q(".ch"), { opacity: 0 });

  const tl = paused();
  tl.to(q(".rail-a"), { scaleY: 1, duration: 1.5, ease: "none" }, 0.2)
    .to(r1, { opacity: 1, duration: 0.15 }, 0.45)
    .to(r2, { opacity: 1, duration: 0.15 }, 1.0);
  const typed = q(".steer-line .ch");
  type(tl, typed, 0.9, 0.028);
  // The caret is 0.55em wide and a character 0.6em, so it can follow the text in
  // percentages of itself, with nothing to measure.
  tl.fromTo(q(".tui-caret"), { xPercent: (-typed.length * 0.6 * 100) / 0.55 }, { xPercent: 0, duration: typed.length * 0.028, ease: `steps(${typed.length})` }, 0.9);
  // The old plan is still visible for a moment, then the turn leaves it behind.
  tl.to(ghosts, { opacity: 0.75, duration: 0.2, stagger: 0.12 }, 1.35)
    .to(q(".rail-ghost"), { scaleY: 1, duration: 0.4, ease: "none" }, 1.45)
    .to(q(".tui-input"), { x: 6, duration: 0.05, yoyo: true, repeat: 3, ease: "none" }, 2.0)
    .to(ghosts, { opacity: 0.4, duration: 0.3 }, 2.15)
    .to(q(".rail-bend"), { opacity: 1, duration: 0.12 }, 2.1)
    .to(q(".rail-b"), { scaleY: 1, duration: 1.1, ease: "none" }, 2.2);
  after.forEach((row, i) => tl.to(row, { opacity: 1, x: 0, duration: 0.4 }, 2.3 + i * 0.45));
  return tl;
}
