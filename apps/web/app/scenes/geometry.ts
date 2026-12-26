// One instrument, one coordinate system. Every scene draws into a 640x600 box
// with the agent at the centre, so the rings line up from scene to scene, with
// the 3D gimbal behind the hero, and with the launch video.
export const W = 640;
export const H = 600;
export const CX = 320;
export const CY = 300;
/** Radius of the permission ring. */
export const GATE = 180;
/** Radius of the sandbox wall. */
export const WALL = 262;

const n = (v: number) => Number(v.toFixed(2));

/** Point at `deg` (0 = right, clockwise) and radius `r` from the centre. */
export function at(deg: number, r: number, cx = CX, cy = CY): [number, number] {
  const a = (deg * Math.PI) / 180;
  return [n(cx + r * Math.cos(a)), n(cy + r * Math.sin(a))];
}

/** SVG path for the arc from `from` to `to` degrees. */
export function arc(from: number, to: number, r: number, cx = CX, cy = CY): string {
  const [x1, y1] = at(from, r, cx, cy);
  const [x2, y2] = at(to, r, cx, cy);
  return `M${x1},${y1}A${r},${r} 0 ${to - from > 180 ? 1 : 0} 1 ${x2},${y2}`;
}

export const Z_PATH = "M24,28 L76,28 L76,39 L46,61 L76,61 L76,72 L24,72 L24,61 L54,39 L24,39 Z";
