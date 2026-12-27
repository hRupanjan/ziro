// The pause and sound buttons ride from the scene marker to the closing mark and
// back. Everything is measured once; after that only transforms change.
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import type { Spot } from "./story";
import { $ } from "./story";

const bottom = (el: Element) => el.getBoundingClientRect().bottom + window.scrollY;

/** `side` is the layout with the marker at the edge of the window. Otherwise it
    lies along the bottom. On the way everything else passes by, so they keep to a
    lane along the right edge that story.css leaves free. */
export function journey(spots: Spot[], end: number, long: boolean, side: boolean, lag: number) {
  const group = $(".controls");
  const pause = group.firstElementChild as HTMLElement;
  const loud = group.children[1] as HTMLElement | undefined; // not when paused, nor without Web Audio
  const from = pause.getBoundingClientRect();
  const berth = $(".berth").getBoundingClientRect();
  // What the end of the page looks like: the berth, seen from the last scroll position.
  const last = ScrollTrigger.maxScroll(window);
  const size = from.height;
  // Small ones, for a mouse, grow to a size that suits the mark.
  const scale = side ? Math.max(1, 44 / size) : 1;
  const home = {
    x: berth.right - from.left - size * scale,
    y: berth.bottom + window.scrollY - last - from.top - (side ? (size + parseFloat(getComputedStyle(group).rowGap)) * scale : 0) - size * scale,
    scale,
  };
  // Paused, they do not travel: they are in one place or in the other.
  if (!long) {
    let there = false;
    return (y: number) => {
      if (there !== (there = y > last - 60)) gsap.set(group, there ? home : { x: 0, y: 0, scale: 1 });
    };
  }

  // Browser bars that slide away make the page end earlier.
  const stop = last - (ScrollTrigger.isTouch ? Math.min(80, (last - end) / 4) : 4);
  const tl = gsap.timeline({ paused: true, defaults: { ease: "sine.inOut" } });
  // They leave the lane when what is above the berth has gone by.
  const clear = (sel: string, top: number) => gsap.utils.clamp(end, stop - 200, bottom($(sel)) - top + 8);
  if (side) {
    // Down the lane as the marker goes, then a turn up and into the berth.
    const low = window.innerHeight - group.getBoundingClientRect().bottom - 28;
    const out = clear(".index", from.top + Math.min(low, home.y));
    tl.to(group, { y: low, duration: out - end }, end)
      .to(group, { x: home.x, scale, duration: stop - out, ease: "power2.inOut" }, out)
      .to(group, { y: home.y, duration: stop - out, ease: "power2.out" }, out);
  } else {
    // Next to each other in the marker's strip, one above the other in the lane. They
    // change places while nothing but empty page goes by.
    const lane = document.documentElement.clientWidth - 3 - size - from.left;
    const rise = loud ? -size - 6 : 0;
    const first = spots[0].top / 2;
    const gap = parseFloat(getComputedStyle($(".film")).paddingTop);
    const out = clear(".close > :first-child", from.top + home.y + rise);
    tl.fromTo(group, { x: lane }, { x: 0, duration: first }, first)
      .to(group, { x: lane, duration: gap }, end)
      .to(group, { y: home.y, duration: stop - end - gap }, end + gap)
      .to(group, { x: home.x, duration: stop - out }, out);
    if (loud) {
      const x = -loud.offsetLeft;
      tl.fromTo(loud, { x }, { x: 0, duration: first }, first)
        .fromTo(loud, { y: rise }, { y: 0, duration: first, ease: "sine.in" }, first)
        .to(loud, { x, duration: gap }, end)
        .to(loud, { y: rise, duration: gap, ease: "sine.out" }, end);
    }
  }
  ScrollTrigger.create({ animation: tl, start: 0, end: stop, scrub: lag });
}
