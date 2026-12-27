"use client";

import { useGSAP } from "@gsap/react";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { DIAL } from "./Dial";
import { hint } from "./hint";
import { journey } from "./journey";
import * as scenes from "./scenes/timelines";
import * as sense from "./sense";
import type { Cue } from "./sound";
import { $, $$, buildStory, gimbal, survey } from "./story";

gsap.registerPlugin(useGSAP, ScrollTrigger);
// Sizes are handled below, by rebuilding. The address bar coming and going does
// not change any of them.
ScrollTrigger.config({ autoRefreshEvents: "none", ignoreMobileResize: true });

const VERDICT: Record<scenes.Choice, string> = {
  allow: "Runs once. The next one waits again.",
  allow_session: "Open for this thread.",
  allow_always: "Open from now on.",
  deny: "It never ran.",
};

/** The same condition story.css uses for its long layout. */
const LONG =
  "(scripting: enabled) and (prefers-reduced-motion: no-preference) and ((min-height: 520px) or ((min-width: 640px) and (min-height: 320px)))";
const TURN_ON = "Turn on sound";
const SPEAKER = "M2,9h4l6,-5v16l-6,-5h-4z";
const WAVES = "M15.5,8.5a5,5 0 0 1 0,7M18.5,5a10,10 0 0 1 0,14";
// The parts of the mark come together.
const CLOSE: Cue[] = [[0.05, "whoosh", 0.4, 0, -5], [0.9, "impact", 0.8, 0, 0, 18], [0.94, "chime", 0.5]];
const REDUCE = "(prefers-reduced-motion: reduce)";
const matches = (q: string) => window.matchMedia(q).matches;

/** Seconds the picture takes to catch up with the scroll position. */
const LAG = 0.3;

export default function Motion() {
  const [still, setStill] = useState(false);
  // Counts up whenever the page changes size, to measure and build again.
  const [size, setSize] = useState(0);
  const [reduce, setReduce] = useState(() => matches(REDUCE));
  const [slot] = useState(() => $(".controls"));
  const sound = useSyncExternalStore(sense.subscribe, sense.sound);
  // Where the reader is, as a section and how far into it, so that a resize or
  // the pause button can bring them back to the same scene.
  const place = useRef<{ el: HTMLElement; f: number; story: string; long: boolean } | null>(null);

  useEffect(() => {
    const story = $(".story");
    const box = () => `${story.offsetWidth}x${story.offsetHeight}`;
    let was = box();
    let timer: ReturnType<typeof setTimeout>;
    const watch = new ResizeObserver(() => {
      sense.placing();
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (box() !== was) setSize((n) => n + 1);
        was = box();
      }, 140);
    });
    watch.observe(story);
    // Shrinking the window can scroll the page before the observer hears of it. On a
    // phone it is only the address bar.
    const resize = () => ScrollTrigger.isTouch !== 1 && sense.placing();
    window.addEventListener("resize", resize);
    const media = window.matchMedia(REDUCE);
    const change = () => setReduce(media.matches);
    media.addEventListener("change", change);
    return () => {
      clearTimeout(timer);
      watch.disconnect();
      window.removeEventListener("resize", resize);
      media.removeEventListener("change", change);
    };
  }, []);

  // Sound and touch, only while things move.
  useEffect(() => (still || reduce || !sense.able() ? undefined : sense.awake()), [still, reduce]);

  // Until sound has started, say once that there is some.
  useEffect(() => (still || reduce || !sense.able() || sound !== "waiting" ? undefined : hint()), [still, reduce, sound]);

  // "Also on board": each icon acts out its feature, once on the way into view and
  // again on hover or focus. The moves are CSS; this only says when.
  useEffect(() => {
    if (still || reduce) return;
    const links = $$<HTMLAnchorElement>(".index li a");
    const timers: ReturnType<typeof setTimeout>[] = [];
    const play = (a: Element) => {
      if (a.hasAttribute("data-play")) return;
      a.setAttribute("data-play", "");
      const runs = $("svg", a).getAnimations({ subtree: true });
      Promise.allSettled(runs.map((r) => r.finished)).then(() => a.removeAttribute("data-play"));
    };
    const enter = (e: Event) => {
      const a = e.currentTarget as Element;
      if (!a.hasAttribute("data-play")) sense.play([[0, "tick", 0.2]]);
      play(a);
    };
    const first = (a: Element, i: number) => {
      play(a);
      // A few of them are enough to hear the row come alive.
      if (i % 4 === 0) sense.cross([[1, "click", 0.12, 0, i / 2]], 0, 1);
    };
    const seen = new IntersectionObserver(
      (entries) =>
        entries
          .filter((e) => e.isIntersecting)
          .forEach(({ target }, i) => {
            seen.unobserve(target);
            timers.push(setTimeout(first, i * 80, target, i));
          }),
      { threshold: 1, rootMargin: "0px 0px -10% 0px" },
    );
    for (const a of links) {
      seen.observe(a);
      a.addEventListener("pointerenter", enter);
      a.addEventListener("focus", enter);
    }
    return () => {
      seen.disconnect();
      timers.forEach(clearTimeout);
      for (const a of links) {
        a.removeEventListener("pointerenter", enter);
        a.removeEventListener("focus", enter);
      }
    };
  }, [still, reduce]);

  useGSAP(
    (_, contextSafe) => {
      const safe = contextSafe!;
      const html = document.documentElement;
      html.toggleAttribute("data-still", still);
      const long = !still && matches(LONG);
      const quiet = still || reduce;
      sense.placing();
      const cleanups: (() => void)[] = [];
      const later: (() => unknown)[] = []; // work that can wait, one piece per idle moment
      const listen = <K extends keyof WindowEventMap>(to: Window | Element, type: K, fn: (e: WindowEventMap[K]) => void) => {
        to.addEventListener(type, fn as EventListener, { passive: true });
        cleanups.push(() => to.removeEventListener(type, fn as EventListener));
      };

      /* ----- keep the reader's place ----- */
      const story = $(".story");
      const box = `${story.offsetWidth}x${story.offsetHeight}`;
      const was = place.current;
      if (was && was.story !== box) {
        // Only the story is laid out differently when it is paused.
        if (was.long === long || !story.contains(was.el)) window.scrollTo(0, was.el.getBoundingClientRect().top + window.scrollY + was.f * was.el.offsetHeight);
        else was.el.scrollIntoView();
      }
      const spotted = $$("[data-spot]").map((el) => ({ el, top: el.getBoundingClientRect().top + window.scrollY, h: el.offsetHeight }));
      const keep = () => {
        // Mid-resize the numbers above are stale: keep the last good answer.
        if (`${story.offsetWidth}x${story.offsetHeight}` !== box) return;
        const { el, top, h } = spotted.findLast((e) => e.top <= window.scrollY + 1) ?? spotted[0];
        place.current = { el, f: (window.scrollY - top) / h, story: box, long };
      };
      keep();

      /* ----- the gimbals ----- */
      const rig = gimbal($(".rig .cell"));
      const closing = gimbal($('[data-scene="close"]'));
      const spots = survey();
      const gateEl = $("#gate");
      const gateSpot = spots.find((s) => s.name === "gate")!;
      const waits = gateSpot.top + gateSpot.h + gateSpot.p;

      // First, because the story is measured in its own layout.
      if (long) {
        html.setAttribute("data-story", "");
        cleanups.push(() => html.removeAttribute("data-story"));
      }
      const told = long ? buildStory(spots, rig, safe) : undefined;
      const gateAt = spots.indexOf(gateSpot);
      const end = told?.total ?? 0;
      let trigger: ScrollTrigger | undefined;

      if (told) {
        trigger = ScrollTrigger.create({
          animation: told.tl,
          start: 0,
          end,
          scrub: LAG,
          onScrubComplete: (self) => {
            self.getTween().duration(LAG);
            told.rest();
          },
        });
        // Enough for where the reader is. The rest follows in small pieces, one per
        // idle moment, and all at once if they scroll first.
        const addAll = () => {
          while (told.addNext());
        };
        told.addNext();
        if (window.scrollY > 0) {
          addAll();
          told.update();
        } else {
          listen(window, "scroll", addAll);
          rig.render();
        }
        later.push(...spots.map(() => told.addNext), ...spots.map((_, i) => () => told.build(i)));
      } else {
        // Every other scene is already drawn finished. This one is finished when
        // the call is waiting for an answer.
        scenes.gateArrive(gateEl, 0).progress(1);
      }

      /* ----- the gate is real: it waits until someone decides ----- */
      const verdict = $(".verdict", gateEl);
      let answer: { tl: gsap.core.Timeline; from: number; held: boolean } | undefined;
      const rearm = () => {
        if (!answer) return;
        answer.tl.progress(0, true).kill();
        answer = undefined;
        verdict.textContent = "";
        const arrive = told?.scene[gateAt];
        if (arrive?.tl) arrive.tl.time(0).time(arrive.v * arrive.tl.duration());
      };
      // Scrolling back rewinds: first the answer, then the call itself. Scrolling
      // on keeps the answer, or keeps the call waiting.
      const rewind = (y: number) => {
        if (!answer || !told) return;
        const reach = Math.min(answer.from - waits, window.innerHeight * 0.15);
        const left = reach > 0 ? (y - waits) / reach : y < waits ? 0 : 1;
        if (left <= 0) rearm();
        else if (left < 1) {
          answer.held = true;
          answer.tl.pause().progress(left);
        } else if (answer.held) {
          answer.held = false;
          answer.tl.progress(1);
        }
      };
      for (const b of $$<HTMLButtonElement>(".choice", gateEl)) {
        const choice = b.dataset.choice as scenes.Choice;
        const decide = safe(() => {
          rearm();
          if (told) {
            if (window.scrollY < waits) window.scrollTo(0, gateSpot.anchor);
            told.build(gateAt).progress(1);
          }
          const tl = scenes.gateDecide(gateEl, choice);
          answer = { tl, from: window.scrollY, held: false };
          let was = 0;
          // The reader's own click: heard even at the end of a flight.
          tl.eventCallback("onUpdate", () => sense.cross(scenes.ANSWERS[choice], was, (was = tl.time()), true));
          if (quiet) answer.tl.progress(1);
          else answer.tl.play();
          verdict.textContent = VERDICT[choice];
        });
        listen(b, "click", decide);
      }
      cleanups.push(rearm);

      /* ----- the marker, and the buttons that leave it ----- */
      const dial = $(".dial");
      const marks = $$<HTMLAnchorElement>(".dial-arc a");
      const side = getComputedStyle($(".rig")).display === "block";
      const settle = reduce ? undefined : journey(spots, end, long, side, LAG);
      const stops = [0, ...spots.map((s) => (long ? s.anchor : s.top))];
      const pin = $(".dial-pin", dial);
      let current = -1;
      const point = (y: number) => {
        const i = Math.max(0, stops.findLastIndex((s) => s <= y + (long ? 1 : window.innerHeight * 0.4)));
        const span = (stops[i + 1] ?? Infinity) - stops[i];
        const f = long && Number.isFinite(span) ? gsap.utils.clamp(0, 1, (y - stops[i]) / span) : 0;
        pin.setAttribute("transform", `rotate(${(((stops.length - 1) / 2 - i - f) * DIAL.step).toFixed(2)} ${DIAL.cx} ${DIAL.cy})`);
        const near = Math.round(i + f);
        if (near !== current) {
          marks[current]?.removeAttribute("aria-current");
          marks[near].setAttribute("aria-current", "true");
          current = near;
        }
        const steer = spots[spots.length - 1];
        const over = long ? y > end : steer.el.getBoundingClientRect().bottom < window.innerHeight * 0.5;
        const away = over ? "end" : long && !side && y < spots[0].top ? "top" : "";
        if (away) dial.dataset.away = away;
        else delete dial.dataset.away;
      };
      marks.forEach((a, i) =>
        listen(a, "click", () => {
          // Jumping to a scene plays the way there instead of cutting to it.
          if (i) trigger?.getTween().duration(1.1);
          const far = stops[i] - window.scrollY;
          if (trigger && Math.abs(far) > window.innerHeight / 2) sense.fly(far < 0);
        }),
      );

      const frames = spots.map((s) => $(".frame", s.el));
      let live = -2;
      const track = () => {
        const y = window.scrollY;
        keep();
        point(y);
        rewind(y);
        settle?.(y);
        if (!long) return;
        // Frames overlap during a handover. Only the one being shown takes clicks.
        const on = spots.findLastIndex((s) => y >= s.top + s.h * 0.5);
        if (on !== live) frames.forEach((f, i) => (f.style.pointerEvents = i === on ? "" : "none"));
        live = on;
      };
      listen(window, "scroll", track);
      track();
      cleanups.push(() => frames.forEach((f) => (f.style.pointerEvents = "")));

      // A frame that is not on show can still be reached with the keyboard. Go to it.
      if (long) {
        const focus = (e: FocusEvent) => {
          const i = spots.findIndex((s) => s.el.contains(e.target as Node));
          if (i < 0) return;
          const go = () => {
            const y = window.scrollY;
            const { top, h, p, k } = spots[i];
            const need = i === gateAt ? waits : top + h;
            if (y < need || y > top + h + p + k) window.scrollTo(0, spots[i].anchor);
          };
          if ((e.target as Element).matches(":focus-visible")) requestAnimationFrame(go);
        };
        story.addEventListener("focusin", focus);
        cleanups.push(() => story.removeEventListener("focusin", focus));
      }

      /* ----- what moves by itself: the mark, first and last ----- */
      if (!quiet) {
        const hero = $(".rig .cell");
        const awake = () => window.scrollY < (long ? spots[0].top : hero.offsetTop + hero.offsetHeight + window.innerHeight);
        listen(window, "scroll", () => rig.idle.paused(!awake()));
        rig.idle.paused(!awake());
        // One flick to start it spinning, then it keeps itself level.
        if (window.scrollY < 80) {
          gsap.from(rig.s, { flick: 420, duration: 3, ease: "power3.out" });
          gsap.from(rig.s, { eased: 0, duration: 0.9, ease: "power3.out" });
        }

        // The finale: the parts come in from every direction and lock into the mark.
        const cell = $('[data-scene="close"]');
        closing.s.apart = 1;
        closing.render();
        later.unshift(() => {
          let was = 0;
          sense.placing();
          ScrollTrigger.create({
            animation: gsap.to(closing.s, {
              apart: 0,
              ease: "power2.inOut",
              onUpdate() {
                closing.render();
                const now = this.progress();
                // Locking is an arrival. The way there and back is not.
                sense.cross(CLOSE, was, now, now > was && now > 0.8);
                was = now;
              },
            }),
            trigger: cell,
            start: "top 95%",
            end: () => `+=${Math.min(window.innerHeight * 0.75, ScrollTrigger.maxScroll(window) - (cell.getBoundingClientRect().top + window.scrollY - window.innerHeight * 0.95) - 4)}`,
            scrub: LAG,
          });
          ScrollTrigger.create({
            trigger: cell,
            start: "top bottom",
            end: "bottom top",
            onToggle: (self) => closing.idle.paused(!self.isActive),
          });
        });

        // The rings lean towards the pointer. The core never does.
        if (matches("(hover: hover) and (pointer: fine)")) {
          const x = gsap.quickTo(rig.s, "px", { duration: 0.9, ease: "power2.out" });
          const y = gsap.quickTo(rig.s, "py", { duration: 0.9, ease: "power2.out" });
          listen(window, "pointermove", (e) => {
            if (window.scrollY > spots[0].top) return;
            x((e.clientX / window.innerWidth - 0.5) * 16);
            y((0.5 - e.clientY / window.innerHeight) * 16);
          });
        }
      }

      const wait = window.requestIdleCallback ?? ((f: () => void) => window.setTimeout(f, 60));
      const next = safe(() => {
        later.shift()?.();
        if (later.length) idling = wait(next);
      });
      let idling = wait(next);
      cleanups.push(() => (window.cancelIdleCallback ?? clearTimeout)(idling));

      return () => {
        cleanups.forEach((f) => f());
        for (const g of [rig, closing]) for (const e of $$(".g-tilt, .g-ring, .g-core", g.cell)) e.removeAttribute("style");
      };
    },
    { dependencies: [still, size, reduce], revertOnUpdate: true },
  );

  if (reduce) return null;
  const flip = () => {
    sense.placing();
    setStill(!still);
  };
  return createPortal(
    <>
      <button type="button" className="motion-toggle" aria-label={still ? "Play motion" : "Pause motion"} onClick={flip}>
        <svg viewBox="0 0 24 24" aria-hidden="true">
          {still ? <path d="M7,4l13,8l-13,8z" /> : <path d="M6,4h4v16h-4zM14,4h4v16h-4z" />}
        </svg>
      </button>
      {still || !sense.able() ? null : (
        <button
          type="button"
          className="motion-toggle sound-toggle"
          data-sound={sound}
          aria-label={sound === "waiting" ? TURN_ON : "Sound"}
          aria-pressed={sound === "on"}
          onClick={sense.toggle}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d={SPEAKER} />
            {/* No waves while it is silent. */}
            {sound === "waiting" ? null : <path className="line" d={sound === "off" ? "M16,9l6,6M22,9l-6,6" : WAVES} />}
          </svg>
          {/* What hint.ts opens. The button already has this name. */}
          <span className="say" aria-hidden="true">
            {TURN_ON}
            <svg viewBox="0 0 24 24">
              <path d={SPEAKER} />
              <path className="line" d={WAVES} />
            </svg>
          </span>
        </button>
      )}
    </>,
    slot,
  );
}
