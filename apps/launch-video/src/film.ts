// The master timeline. One paused GSAP timeline, seekable to any frame: no
// callbacks, clocks or random numbers decide what a frame looks like.
import gsap from "gsap";
import * as scenes from "../../web/app/scenes/timelines";
import { AT, BURST, DURATION, PRESS, WORDS } from "./cues.mjs";

declare global {
  interface Window {
    __timelines: Record<string, gsap.core.Timeline>;
  }
}

const $ = (s: string) => document.querySelector(s)!;
const $$ = (s: string) => gsap.utils.toArray<HTMLElement>(s);
const wide = document.documentElement.dataset.format === "landscape";

const master = gsap.timeline({ paused: true, defaults: { ease: "power3.out" } });

const cut = (id: string, from: number, to: number) => {
  gsap.set(`#${id}`, { autoAlpha: from === 0 ? 1 : 0 });
  if (from > 0) master.set(`#${id}`, { autoAlpha: 1 }, from);
  if (to < DURATION) master.set(`#${id}`, { autoAlpha: 0 }, to);
};

/** Lines rise out of their own baseline, quickly, and are simply gone at the cut. */
const rise = (root: string, at: number) => {
  gsap.set(`${root} .line-in`, { yPercent: 112 });
  master.to(`${root} .line-in`, { yPercent: 0, duration: 0.55, ease: "expo.out", stagger: 0.07 }, at);
};

/* ---------- opening: the problem, then the answer ---------- */

cut("open", AT.open, AT.rules);

const RING = { outer: "#open .g-outer", mid: "#open .g-mid", inner: "#open .g-inner", core: "#open .g-core" };
gsap.set("#open .inst", { x: wide ? -382 : 0, y: wide ? -96 : 0, scale: wide ? 0.8 : 1 });
gsap.set([RING.outer, RING.mid, RING.inner], { opacity: 0 });
gsap.set(RING.inner, { "--x": "0deg", "--z": "0deg", "--spin": "0deg", "--k": 3.4 });
gsap.set(RING.mid, { "--x": "0deg", "--z": "0deg", "--spin": "0deg" });
gsap.set(RING.core, { scale: 1 });
gsap.set("#say-2, #say-3", { opacity: 0 });

// Commands pour out. They are still travelling when the ring lands.
master.to(RING.core, { scale: 0.62, duration: 0.3, ease: "power3.inOut" }, 0);
$$(".cmd").forEach((el, i) => {
  const [ex, ey] = (wide ? el.dataset.wide! : el.dataset.tall!).split(",").map(Number);
  const at = (k: number) => ({ x: ex * k, y: ey * k });
  const start = BURST.from + i * BURST.every;
  gsap.set(el, { xPercent: -50, yPercent: -50, opacity: 0, scale: 0.3, ...at(0.08) });
  master
    .to(el, { opacity: 1, duration: 0.12, ease: "none" }, start)
    .to(el, { scale: 1, duration: 0.5, ease: "power2.out" }, start)
    .to(el, { ...at(0.94), duration: 0.6, ease: "expo.out" }, start)
    .to(el, { ...at(1), duration: AT.slam + 0.06 - start - 0.6, ease: "none" }, start + 0.6)
    .to(el, { ...at(0.1), scale: 0.25, opacity: 0, duration: 0.42, ease: "power3.in" }, AT.slam + 0.06)
    .to(RING.core, { scale: 0.68, duration: 0.04, ease: "power2.out" }, start)
    .to(RING.core, { scale: 0.62, duration: 0.1, ease: "power2.in" }, start + 0.05);
});

master
  .fromTo("#say-1", { scale: 1.05 }, { scale: 1, duration: 0.45, ease: "expo.out" }, 0)
  .set("#say-1", { opacity: 0 }, 1.75)
  .set("#say-2", { opacity: 1 }, 1.75)
  .set("#say-2", { opacity: 0 }, AT.slam)
  .set("#say-3", { opacity: 1 }, AT.slam + 0.25)
  .fromTo("#say-3", { scale: 1.5 }, { scale: 1, duration: 0.35, ease: "expo.out" }, AT.slam + 0.25)
  .set("#say-3", { opacity: 0 }, AT.title);

// The ring slams shut around everything.
master
  .set(RING.inner, { opacity: 1 }, AT.slam - 0.2)
  .to(RING.inner, { "--k": 1, duration: 0.3, ease: "power4.in" }, AT.slam - 0.2)
  .to(RING.inner, { "--k": 1.05, duration: 0.08, ease: "power2.out", yoyo: true, repeat: 1 }, AT.slam + 0.1)
  .to(RING.outer, { opacity: 1, duration: 0.05 }, AT.slam + 0.1)
  .fromTo(RING.outer, { scale: 1.5 }, { scale: 1, duration: 0.45, ease: "expo.out" }, AT.slam + 0.1)
  .to("#open .g-tilt", { x: 7, duration: 0.035, yoyo: true, repeat: 5, ease: "none" }, AT.slam + 0.1);

// It opens up into the mark.
master
  .to("#open .inst", { x: 0, y: 0, scale: 1, duration: 0.9, ease: "power3.inOut" }, AT.title - 0.2)
  .set(RING.mid, { opacity: 1 }, AT.title - 0.05)
  .to(RING.core, { scale: 1, duration: 0.9, ease: "back.out(1.5)" }, AT.title - 0.05)
  .to(RING.mid, { "--x": "58deg", "--z": "38deg", "--spin": "-300deg", duration: 2.6, ease: "expo.out" }, AT.title - 0.05)
  .to(RING.inner, { "--x": "64deg", "--z": "-28deg", "--spin": "340deg", duration: 2.6, ease: "expo.out" }, AT.title - 0.05)
  .to(RING.outer, { rotationY: 20, rotationX: -10, duration: 2.6, ease: "expo.out" }, AT.title - 0.05);
gsap.set(".titles", { opacity: 0 });
master.set(".titles", { opacity: 1 }, AT.title + 0.2);
gsap.set(".name", { opacity: 0, x: -24 });
master.to(".name", { opacity: 1, x: 0, duration: 0.5 }, AT.title + 0.25);
rise(".claim", AT.title + 0.45);

// Then it levels out: from here on the rings are the scenes' rings.
master
  .to(RING.mid, { "--x": "0deg", "--spin": "-360deg", opacity: 0, duration: 0.75, ease: "power3.inOut" }, AT.rules - 0.9)
  .to(RING.inner, { "--x": "0deg", "--spin": "450deg", "--k": 0.871, duration: 0.75, ease: "power3.inOut" }, AT.rules - 0.9)
  .to(RING.outer, { rotationY: 0, rotationX: 0, duration: 0.75, ease: "power3.inOut" }, AT.rules - 0.9)
  .to(RING.core, { scale: 0.579, duration: 0.75, ease: "power3.inOut" }, AT.rules - 0.9)
  .to(".titles", { opacity: 0, duration: 0.25 }, AT.rules - 0.6)
  .to([RING.outer, RING.inner], { opacity: 0, duration: 0.14, ease: "none" }, AT.rules - 0.14);

/* ---------- the scenes ---------- */

type Shot = "rules" | "gate" | "wall" | "team" | "tools";
const play = (id: Shot, to: number, build: (el: Element) => gsap.core.Timeline) => {
  cut(id, AT[id], to);
  rise(`#${id} .cap`, AT[id] + 0.05);
  master.add(build($(`#${id}`)).paused(false), AT[id]);
  // A slow push keeps a held frame alive.
  master.fromTo(`#${id} .art`, { scale: 1 }, { scale: 1.035, duration: to - AT[id], ease: "none" }, AT[id]);
};

play("rules", AT.gate, scenes.rules);
play("gate", AT.wall, (el) => scenes.gateArrive(el, 1));
gsap.set("#gate .verdict", { opacity: 0 });
master
  .to("#gate .choice:first-child", { scale: 0.9, duration: 0.09, ease: "power2.in" }, AT.gate + PRESS - 0.09)
  .to("#gate .choice:first-child", { scale: 1, duration: 0.25, ease: "back.out(3)" }, AT.gate + PRESS)
  .add(scenes.gateDecide($("#gate"), "allow").paused(false), AT.gate + PRESS)
  .to("#gate .verdict", { opacity: 1, duration: 0.2 }, AT.gate + PRESS + 0.7);
play("wall", AT.team, scenes.wall);
play("team", AT.tools, scenes.team);
play("tools", AT.steer, scenes.tools);

cut("steer", AT.steer, AT.words);
rise("#steer .cap", AT.steer + 0.05);
gsap.set("#steer .tui", { y: 60, opacity: 0 });
master.to("#steer .tui", { y: 0, opacity: 1, duration: 0.5, ease: "expo.out" }, AT.steer);
master.add(scenes.steer($("#steer")).paused(false), AT.steer + 0.15);

/* ---------- everything else, at speed ---------- */

cut("words", AT.words, AT.end);
gsap.set(".word", { opacity: 0 });
$$(".word").forEach((w, i) => {
  const t = AT.words + i * 0.5;
  master.set(w, { opacity: 1 }, t);
  master.fromTo(w, { scale: 1.07 }, { scale: 1, duration: 0.45, ease: "expo.out" }, t);
  if (i < WORDS.length - 1) master.set(w, { opacity: 0 }, t + 0.5);
});

/* ---------- end card ---------- */

cut("end", AT.end, DURATION);
master
  .fromTo("#end .g-core", { scale: 0.5 }, { scale: 1, duration: 0.7, ease: "back.out(1.8)" }, AT.end)
  .fromTo("#end .g-outer", { scale: 1.6, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.6, ease: "expo.out" }, AT.end)
  .fromTo("#end .g-mid", { "--x": "0deg", "--z": "10deg", "--spin": "0deg", opacity: 0 }, { "--x": "56deg", "--z": "36deg", "--spin": "-260deg", opacity: 1, duration: 5, ease: "expo.out" }, AT.end)
  .fromTo("#end .g-inner", { "--x": "0deg", "--z": "10deg", "--spin": "0deg", opacity: 0 }, { "--x": "63deg", "--z": "-27deg", "--spin": "300deg", opacity: 1, duration: 5, ease: "expo.out" }, AT.end);
gsap.set("#end .card > *", { opacity: 0, y: 26 });
master.to("#end .card > *", { opacity: 1, y: 0, duration: 0.55, ease: "expo.out", stagger: 0.25 }, AT.end + 0.35);

window.__timelines = window.__timelines || {};
window.__timelines.main = master;
