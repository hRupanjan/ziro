"use client";

import dynamic from "next/dynamic";
import { Component, useEffect, useState } from "react";

// GSAP and everything that moves arrive after the page is readable. The page is
// complete without them.
const Motion = dynamic(() => import("./Motion"), { ssr: false });

// If the motion code ever throws, the still page has to survive it.
class Quietly extends Component<{ children: React.ReactNode }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? null : this.props.children;
  }
}

export default function MotionGate() {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if ("requestIdleCallback" in window) {
      const id = requestIdleCallback(() => setReady(true), { timeout: 1200 });
      return () => cancelIdleCallback(id);
    }
    const t = setTimeout(() => setReady(true), 200);
    return () => clearTimeout(t);
  }, []);

  return ready ? (
    <Quietly>
      <Motion />
    </Quietly>
  ) : null;
}
