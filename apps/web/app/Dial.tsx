// The scene marker: a stretch of the instrument's own graduated ring, one long
// tick per scene, with the neon pin riding along its rim, clear of the ticks. Plain anchor links, so
// it works before and without any script; Motion.tsx only moves the pin.
export const DIAL = { cx: 308, cy: 98, r: 300, step: 5.35 };

const point = (deg: number, r: number) => {
  const a = (deg * Math.PI) / 180;
  return [(DIAL.cx - r * Math.cos(a)).toFixed(2), (DIAL.cy + r * Math.sin(a)).toFixed(2)];
};
const tick = (deg: number, len: number) => `M${point(deg, DIAL.r)}L${point(deg, DIAL.r - len)}`;

export default function Dial({ marks }: { marks: string[] }) {
  const mid = (marks.length - 1) / 2;
  const deg = marks.map((_, i) => (i - mid) * DIAL.step);
  const minor = Array.from({ length: (marks.length - 1) * 4 + 1 }, (_, i) => (i / 4 - mid) * DIAL.step);
  return (
    <div className="dial">
      <nav className="dial-arc" aria-label="Scenes">
        <svg viewBox="0 0 30 196" aria-hidden="true">
          <path className="dial-minor" d={minor.map((d) => tick(d, 5)).join("")} />
          <path className="dial-major" d={deg.map((d) => tick(d, 13)).join("")} />
          <g className="dial-pin">
            <circle cx={DIAL.cx - DIAL.r - 8} cy={DIAL.cy} r={5} />
          </g>
        </svg>
        {marks.map((m, i) => {
          const name = m[0].toUpperCase() + m.slice(1);
          return (
            <a
              key={m}
              href={i ? `#${m}` : "#top"}
              aria-label={name}
              title={name}
              style={{ "--a": `${point(deg[i], DIAL.r)[1]}px` } as React.CSSProperties}
            />
          );
        })}
      </nav>
      <span className="pause-slot" data-pause="" />
    </div>
  );
}
