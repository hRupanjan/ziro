// The browser's side: one paused GSAP timeline whose only job is to say what
// time it is. The setter draws, so any frame can be asked for in any order.
import { DURATION } from "./cues.mjs";
import { film } from "./film.mjs";
import { paperTile } from "./ink.mjs";
import { paint } from "./stage.mjs";

const canvas = document.getElementById("paper");
const ctx = canvas.getContext("2d");
const { width: W, height: H } = canvas;
const tile = paperTile((w, h) => Object.assign(document.createElement("canvas"), { width: w, height: h }));
const head = {
  at: 0,
  get t() { return this.at; },
  set t(v) { this.at = v; paint(ctx, { W, H, tile, ...film(v, H > W) }); },
};
head.t = 0;
Promise.all(['500 36px "Space Grotesk"', '600 36px "Space Grotesk"', '500 36px "JetBrains Mono"'].map((f) => document.fonts.load(f))).then(() => { head.t = head.at; });

const main = window.gsap.timeline({ paused: true });
main.fromTo(head, { t: 0 }, { t: DURATION, duration: DURATION, ease: "none" }, 0);
window.__timelines = window.__timelines || {};
window.__timelines.main = main;
