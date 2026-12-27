// Nobody looks for sound on a page. So once per visitor, when they have begun to
// scroll, the sound button opens into a pill that says what it does, and closes
// again. It opens only where it covers nothing, and folds when something comes.
import gsap from "gsap";
import { $, $$ } from "./story";

const KEY = "ziro-sound-hint";
const OPEN = 6000; // how long it stays, in ms
const SEEN = 1500; // open for so long, it has been shown

let left = OPEN;
let over = false;
const known = () => {
  try {
    return over || localStorage.getItem(KEY) !== null;
  } catch {
    return over; // blocked: once per page view
  }
};

/** Everything the pill must stay clear of. */
const TAKEN =
  "main :is(h1, h2, p, a, button, text, .install, .panel, .tui, .film-frame):not(.run *, .panel *), .nav a, .foot :is(a, span), .dial-arc a";

export function hint() {
  if (known()) return;
  const button = $(".sound-toggle");
  const pause = $(".controls > :first-child");
  const wide = $(".say", button).offsetWidth;
  const size = button.offsetWidth;
  const taken = $$(TAKEN).map((el) => ({ el, was: el.getBoundingClientRect() }));
  const from = window.scrollY;
  let y = from;
  let last = performance.now();
  let checked = last;
  let calm = 0; // checks in a row that found room
  let open = false;
  let frame = 0;

  /** Where the open pill would be, and whether that is free: now, and all the way to
      where things on the move will be `ahead` calls from now, so it folds in time. */
  const room = (ahead: number) => {
    const p = pause.getBoundingClientRect();
    const k = p.width / size;
    const at = (axis: "x" | "y", offset: number) => (offset + Number(gsap.getProperty(button, axis))) * k;
    const right = p.left + at("x", button.offsetLeft - pause.offsetLeft) + p.width;
    const top = p.top + at("y", button.offsetTop - pause.offsetTop);
    // In the marker's strip there is no room to its left, so it rises above the strip.
    const lift = top <= p.top + 1 ? Math.min(0, p.top - 6 - p.height - top) : 0;
    const box = { left: right - wide * k, right, top: top + lift - 4, bottom: top + lift + p.height + 4 };
    // Every one is measured each time, so that `was` is always from the last call.
    const near = taken.filter((t) => {
      const r = t.el.getBoundingClientRect();
      const go = (edge: "left" | "right" | "top" | "bottom") => (r[edge] - t.was[edge]) * ahead;
      const hit =
        r.width > 0 &&
        r.left + Math.min(0, go("left")) < box.right &&
        r.right + Math.max(0, go("right")) > box.left &&
        r.top + Math.min(0, go("top")) < box.bottom &&
        r.bottom + Math.max(0, go("bottom")) > box.top;
      t.was = r;
      return hit;
    });
    // Between the row and the column the pause button itself is in the way.
    const turning = top > p.top + 1 && top < p.bottom;
    // A panel or the terminal counts even before it has faded in.
    const free = !turning && !near.some(
      ({ el }) => el.matches(".panel, .tui") || (el.checkVisibility?.({ opacityProperty: true, visibilityProperty: true }) ?? true),
    );
    return { free, lift };
  };
  const show = (to: boolean, lift = 0) => {
    open = to;
    button.toggleAttribute("data-open", to);
    button.style.translate = to && lift ? `0 ${lift.toFixed(1)}px` : "";
  };

  // Whatever starts the sound has answered the question.
  const types = ["pointerup", "touchend", "keydown"];
  const act = () => {
    if (navigator.userActivation?.isActive === false) return;
    over = true;
    stop();
  };
  const stop = () => {
    cancelAnimationFrame(frame);
    for (const t of types) document.removeEventListener(t, act, true);
    show(false);
  };

  /** Closed early: next time it still stays long enough to be read. */
  const cut = () => {
    calm = 0;
    left = Math.max(left, OPEN / 2);
    show(false);
  };

  const tick = (now: number) => {
    frame = requestAnimationFrame(tick);
    const step = Math.min(500, now - last); // frames stop in a hidden tab
    last = now;
    // Racing past: nobody reads it, and a slow fold would sweep over things.
    const racing = Math.abs(window.scrollY - y) > 90;
    y = window.scrollY;
    button.toggleAttribute("data-racing", racing);
    if (racing) {
      calm = 0;
      if (open) cut();
      return;
    }
    if (!open) {
      if (Math.abs(window.scrollY - from) < 5 || now - checked < 150) return;
      checked = now;
      const { free, lift } = room(3);
      calm = free ? calm + 1 : 0;
      if (calm > 1) show(true, lift);
      return;
    }
    left -= step;
    if (left < OPEN - SEEN && !over) {
      over = true;
      try {
        localStorage.setItem(KEY, "1");
      } catch {}
    }
    if (left <= 0 && !button.matches(":hover, :focus-visible")) return stop();
    const { free, lift } = room(18);
    if (free) show(true, lift);
    else cut();
  };
  for (const t of types) document.addEventListener(t, act, true);
  frame = requestAnimationFrame(tick);
  return stop;
}
