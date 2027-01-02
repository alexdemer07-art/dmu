import { AudioLines } from "lucide-react";
import { memo, useId } from "react";

export function Logo() {
  return (
    <span className="logo">
      <AudioLines strokeWidth={3} />
      DMU
    </span>
  );
}

// A deterministic printed sleeve. Subdivide each ridge to add fine rock edges.
function ridge(heights: number[], seed: number) {
  let points = heights;
  for (let level = 0; level < 7; level++) {
    const next = [points[0]];
    for (let i = 1; i < points.length; i++) {
      seed = (seed * 16807) % 2147483647;
      next.push(
        (points[i] + points[i - 1]) / 2 +
          (seed / 2147483647 - 0.5) * 35 * 0.62 ** level,
        points[i],
      );
    }
    points = next;
  }
  return (
    "M0 500 " +
    points
      .map(
        (y, i) =>
          "L" +
          ((500 * i) / (points.length - 1)).toFixed(1) +
          " " +
          y.toFixed(1),
      )
      .join("") +
    "V500Z"
  );
}
const mountains = [
  [
    "#eb7954",
    [192, 203, 186, 211, 219, 199, 230, 206, 214, 177, 200, 198, 168],
  ],
  [
    "#cc5044",
    [192, 211, 206, 241, 249, 228, 251, 246, 215, 221, 218, 191, 172],
  ],
  [
    "#983440",
    [212, 224, 234, 261, 274, 258, 271, 267, 255, 234, 245, 219, 230],
  ],
  [
    "#652839",
    [307, 291, 276, 268, 283, 304, 285, 269, 282, 260, 233, 238, 211],
  ],
  [
    "#392132",
    [227, 254, 286, 300, 318, 317, 341, 326, 302, 306, 274, 257, 253],
  ],
  [
    "#1e1928",
    [308, 319, 351, 358, 368, 358, 351, 340, 347, 332, 322, 289, 272],
  ],
  [
    "#100f19",
    [332, 358, 374, 396, 405, 399, 393, 380, 387, 371, 349, 329, 301],
  ],
].map(([color, h], i) => (
  <path key={i} fill={String(color)} d={ridge(h as number[], 2347 + i * 237)} />
));
export const Art = memo(function Art() {
  const id = useId().replace(/[^a-z0-9]/gi, "");
  return (
    <div className="art" aria-hidden="true">
      <div className="vinyl">
        <i />
      </div>
      <svg className="sleeve" viewBox="0 0 500 500">
        <defs>
          <linearGradient id={id + "sky"} x2="0" y2="1">
            <stop stopColor="#ea6851" />
            <stop offset=".49" stopColor="#ffc17e" />
            <stop offset="1" stopColor="#923346" />
          </linearGradient>
          <filter id={id + "dust"}>
            <feTurbulence
              type="fractalNoise"
              baseFrequency=".7"
              numOctaves="3"
              stitchTiles="stitch"
            />
          </filter>
        </defs>
        <path fill={"url(#" + id + "sky)"} d="M0 0H500V500H0Z" />
        <circle cx="280" cy="176" r="95" fill="#ffe5a7" />
        {mountains}
        <path
          d="M106 137q8 -1 12 4q2 -6 11 -7q-6 3 -10 11q-5 -6 -13 -8 M143 124q5 0 9 2q2 -4 7 -4q-5 2 -7 7Z"
          fill="#462333"
        />
        <path
          filter={"url(#" + id + "dust)"}
          opacity=".34"
          d="M0 0H500V500H0Z"
        />
        <g
          fill="#fff1d2"
          fontFamily="monospace"
          fontSize="12"
          letterSpacing="2"
        >
          <text x="26" y="472">
            DMU — 001
          </text>
          <text x="413" y="472">
            STEREO
          </text>
        </g>
        <g stroke="#fff1d2" strokeWidth="5" strokeLinecap="round">
          {[10, 20, 34, 18, 8].map((h, i) => (
            <path
              d={"M" + (29 + 9 * i) + " " + (44 - h / 2) + "v" + h}
              key={i}
            />
          ))}
        </g>
      </svg>
    </div>
  );
});
