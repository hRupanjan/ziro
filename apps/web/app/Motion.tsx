"use client";

import { useGSAP } from "@gsap/react";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { useRef, useState } from "react";
import * as scenes from "./scenes/timelines";

gsap.registerPlugin(useGSAP, ScrollTrigger);

const $ = <T extends Element = HTMLElement>(sel: string, root: ParentNode = document) => root.querySelector<T>(sel);
const $$ = <T extends Element = HTMLElement>(sel: string, root: ParentNode = document) =>
  Array.from(root.querySelectorAll<T>(sel));

const VERDICT: Record<scenes.Choice, string> = {
  allow: "Runs once. The next one waits again.",
  allow_session: "Open for this thread.",
  allow_always: "Open from now on.",
  deny: "It never ran.",
};

/** The mark as a live gyroscope. `flat` 0 is the logo's tilt, 1 is face-on, which
    is exactly where the scenes draw their rings. */
function gimbal(root: Element, drop = 0, grow = 0) {
  const [outer, mid, inner, core, tilt] = [".g-outer", ".g-mid", ".g-inner", ".g-core", ".g-tilt"].map(
    (s) => $(s, root)!,
  );
  const s = { t: 0, flat: 0, spin: 0, px: 0, py: 0, drop, grow };
  const render = () => {
    const up = 1 - s.flat;
    const sway = Math.sin(s.t * 0.5);
    outer.style.transform = `rotateX(${(sway * 16 * up).toFixed(2)}deg) rotateY(${(Math.sin(s.t * 0.37) * 22 * up).toFixed(2)}deg)`;
    // Lean, tilt, then spin in its own plane, like a flywheel. The two leans never
    // cross, so the rings never collapse into one another.
    const ring = (z: number, x: number, spin: number) =>
      `rotate(${z.toFixed(2)}deg) rotateX(${(x * up).toFixed(2)}deg) rotate(${spin.toFixed(2)}deg)`;
    mid.style.transform = ring(34 + Math.sin(s.t * 0.33) * 16, 54 + Math.sin(s.t * 0.42) * 14, -s.t * 10 - s.spin);
    // 54.96/65: the inner ring closes down to the radius of the permission ring.
    const k = 1 - s.flat * (1 - 56.6 / 65);
    inner.style.transform = `${ring(-26 + Math.sin(s.t * 0.27) * 14, 62 + Math.sin(s.t * 0.61) * 8, s.t * 14 + s.spin)} scale(${k.toFixed(4)})`;
    mid.style.opacity = String(1 - s.flat);
    core.style.transform = `scale(${(1 - s.flat * 0.421).toFixed(4)})`;
    tilt.style.transform = `translateY(${(s.drop * up).toFixed(2)}em) scale(${(1 + s.grow * up).toFixed(4)}) rotateX(${(s.py * up).toFixed(2)}deg) rotateY(${(s.px * up).toFixed(2)}deg)`;
  };
  // One long, linear clock. It is paused whenever the gimbal is out of view.
  const idle = gsap.to(s, { t: 3600, duration: 3600, ease: "none", onUpdate: render, paused: true });
  return { s, idle, render };
}

export default function Motion() {
  const [still, setStill] = useState(false);
  const button = useRef<HTMLButtonElement>(null);

  useGSAP(
    () => {
      const mm = gsap.matchMedia();

      mm.add(
        {
          sticky: "(min-width: 900px) and (prefers-reduced-motion: no-preference)",
          flow: "(max-width: 899.98px) and (prefers-reduced-motion: no-preference)",
          reduce: "(prefers-reduced-motion: reduce)",
        },
        (ctx) => {
          const { sticky, reduce } = ctx.conditions as Record<string, boolean>;
          const quiet = reduce || still;
          const cleanups: (() => void)[] = [];

          /* ----- scenes ----- */
          const build: Record<string, (el: Element) => gsap.core.Timeline> = {
            rules: scenes.rules,
            gate: scenes.gateArrive,
            wall: scenes.wall,
            team: scenes.team,
            tools: scenes.tools,
            steer: scenes.steer,
          };
          const tl: Partial<Record<string, gsap.core.Timeline>> = {};
          const el: Record<string, HTMLElement> = {};
          for (const name of Object.keys(build)) {
            el[name] = $(`[data-scene="${name}"]`)!;
            if (!quiet) tl[name] = build[name](el[name]);
          }

          /* ----- the gate is real: it waits until someone decides ----- */
          const verdict = $(".verdict", el.gate)!;
          let outcome: gsap.core.Timeline | undefined;
          const rearm = () => {
            outcome?.progress(0).kill();
            outcome = undefined;
            verdict.textContent = "";
          };
          for (const b of $$<HTMLButtonElement>(".choice", el.gate)) {
            const choice = b.dataset.choice as scenes.Choice;
            const decide = ctx.add(`decide-${choice}`, () => {
              rearm();
              if (quiet) {
                // Nothing moves, but the answer still shows.
                gsap.set($(".call", el.gate), { opacity: choice === "deny" ? 0 : 1 });
                const open = choice === "allow_session" || choice === "allow_always" ? 25 : 0;
                gsap.set($(".leaf-r", el.gate), { rotation: open, svgOrigin: "320 300" });
                gsap.set($(".leaf-l", el.gate), { rotation: -open, svgOrigin: "320 300" });
              } else {
                tl.gate?.progress(1).pause();
                outcome = scenes.gateDecide(el.gate, choice).play();
              }
              verdict.textContent = VERDICT[choice];
            });
            b.addEventListener("click", decide as EventListener);
            cleanups.push(() => b.removeEventListener("click", decide as EventListener));
          }

          /* ----- the hero gimbal ----- */
          const stageHero = $(".stage-hero")!;
          // Beside the headline it hangs lower and larger; the CSS holds the same pose.
          const hero = sticky ? gimbal(stageHero, 10, 0.12) : gimbal(stageHero);
          const closing = gimbal($('[data-scene="close"]')!);

          const show = (name: string) => {
            for (const s of $$(".stage")) {
              const on = s === (name === "hero" ? stageHero : el[name]);
              s.toggleAttribute("data-on", on);
              const key = s.dataset.scene;
              const t = key ? tl[key] : undefined;
              if (!t) continue;
              if (key === "gate") rearm();
              if (on) t.restart();
              else t.pause();
            }
            if (!quiet) hero.idle.paused(name !== "hero");
          };

          if (sticky) {
            const first = $("[data-chapter]")!;
            // Scrolling away from the hero levels the gimbal until its rings are
            // the rings the first scene uses.
            const level = gsap.to(hero.s, { flat: 1, ease: "power1.inOut", onUpdate: hero.render });
            ScrollTrigger.create({ animation: level, trigger: first, start: "top bottom", end: "top 50%", scrub: quiet ? true : 0.4 });
            ScrollTrigger.create({ trigger: first, start: "top 45%", onLeaveBack: () => show("hero") });
            for (const c of $$("[data-chapter]")) {
              const on = () => show(c.dataset.chapter!);
              ScrollTrigger.create({ trigger: c, start: "top 45%", end: "bottom 45%", onEnter: on, onEnterBack: on });
            }
          } else if (!quiet) {
            for (const s of $$(".stage[data-scene]")) {
              const t = tl[s.dataset.scene!];
              if (!t) continue;
              ScrollTrigger.create({
                trigger: s,
                start: "top 62%",
                end: "bottom top",
                onEnter: () => t.play(),
                onLeave: () => t.pause(),
                onEnterBack: () => t.play(),
                onLeaveBack: () => t.pause(),
              });
            }
          }

          if (!quiet) {
            ScrollTrigger.create({
              trigger: el.steer,
              start: "top 55%",
              end: "bottom top",
              onEnter: () => tl.steer?.play(),
              onLeave: () => tl.steer?.pause(),
              onEnterBack: () => tl.steer?.play(),
            });
            ScrollTrigger.create({
              trigger: '[data-scene="close"]',
              start: "top bottom",
              end: "bottom top",
              onToggle: (self) => closing.idle.paused(!self.isActive),
            });
            ScrollTrigger.create({
              trigger: stageHero,
              start: "top bottom",
              end: "bottom top",
              onToggle: (self) => {
                if (!sticky) hero.idle.paused(!self.isActive);
              },
            });

            // One flick to start it spinning, then it keeps itself level.
            if (window.scrollY < 80) gsap.from(hero.s, { spin: 420, duration: 3, ease: "power3.out" });
            if (sticky && window.scrollY < window.innerHeight * 0.5) hero.idle.play();

            // The rings lean towards the pointer. The core never does.
            if (window.matchMedia("(hover: hover) and (pointer: fine)").matches) {
              const x = gsap.quickTo(hero.s, "px", { duration: 0.9, ease: "power2.out" });
              const y = gsap.quickTo(hero.s, "py", { duration: 0.9, ease: "power2.out" });
              const { innerWidth: w, innerHeight: h } = window;
              const move = (e: PointerEvent) => {
                x((e.clientX / w - 0.5) * 16);
                y((0.5 - e.clientY / h) * 16);
              };
              window.addEventListener("pointermove", move, { passive: true });
              cleanups.push(() => window.removeEventListener("pointermove", move));
            }
          }

          return () => {
            cleanups.forEach((f) => f());
            rearm();
          };
        },
      );
    },
    { dependencies: [still], revertOnUpdate: true },
  );

  return (
    <button
      ref={button}
      type="button"
      className="motion-toggle"
      onClick={() => setStill((v) => !v)}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        {still ? <path d="M7,4l13,8l-13,8z" /> : <path d="M6,4h4v16h-4zM14,4h4v16h-4z" />}
      </svg>
      <span>{still ? "Play motion" : "Pause motion"}</span>
    </button>
  );
}
