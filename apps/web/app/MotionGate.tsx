"use client";

import { Component, type ComponentType, useEffect, useState } from "react";

/** Give the page back its simple layout: every scene finished, nothing pinned. */
const settle = () => document.documentElement.setAttribute("data-still", "");

// If the motion code ever throws, the still page has to survive it.
class Quietly extends Component<{ children: React.ReactNode }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch() {
    settle();
  }
  render() {
    return this.state.failed ? null : this.props.children;
  }
}

const idle = () =>
  new Promise<void>((done) => {
    if ("requestIdleCallback" in window) requestIdleCallback(() => done(), { timeout: 800 });
    else setTimeout(done, 60);
  });

// GSAP and everything that moves arrive after the page is readable, in pieces, so
// that no single one holds up a tap or a scroll. The page is complete without them.
async function load() {
  if (document.readyState !== "complete") {
    await new Promise((done) => window.addEventListener("load", done, { once: true }));
  }
  await document.fonts.ready; // sizes are measured once, so measure the real ones
  await idle();
  await import("gsap");
  await idle();
  await import("gsap/ScrollTrigger");
  await idle();
  return (await import("./Motion")).default;
}

export default function MotionGate() {
  const [Motion, setMotion] = useState<ComponentType | null>(null);

  useEffect(() => {
    let gone = false;
    load().then((m) => gone || setMotion(() => m), settle);
    return () => {
      gone = true;
    };
  }, []);

  return Motion ? (
    <Quietly>
      <Motion />
    </Quietly>
  ) : null;
}
