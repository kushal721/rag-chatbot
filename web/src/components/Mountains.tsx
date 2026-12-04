/**
 * Layered mountain scenery drawn as SVG: no image files, no third-party requests.
 * A seed makes each trek's ridgeline different but stable between builds.
 */
import { useId } from "react";

export interface Palette {
  sky: [string, string];
  layers: [string, string, string]; // far (snowy) → near (dark)
  sun?: string;
}

export const PALETTES: Palette[] = [
  { sky: ["#fde2c3", "#f2a07b"], layers: ["#fbf4ec", "#9a7896", "#3b3355"], sun: "#fff3df" },
  { sky: ["#d6e8f7", "#93bde3"], layers: ["#ffffff", "#6c86a8", "#1f3a5f"], sun: "#ffffff" },
  { sky: ["#e7f0e1", "#b3cdb0"], layers: ["#f5f7f2", "#6f8f72", "#2f4a3a"] },
  { sky: ["#d8d3ee", "#958dca"], layers: ["#f0edf8", "#5f5a8f", "#2b2850"], sun: "#fdf6ff" },
  { sky: ["#e3e8ee", "#a9b6c5"], layers: ["#f8f9fb", "#7a8696", "#2e3a48"] },
];

function random(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * A natural-looking ridge from x=0 to `width`, closed along the bottom: midpoint displacement
 * (each subdivision moves the midpoint by a random amount that halves at every level).
 */
export function ridgePath(
  seed: number,
  width: number,
  height: number,
  base: number, // lowest ridge height from the bottom, 0..1 of height
  amplitude: number, // how high peaks rise above `base`, 0..1 of height
  levels: number, // 2^levels segments
): string {
  const rnd = random(seed);
  const n = 2 ** levels;
  const values = new Array<number>(n + 1).fill(0);
  values[0] = rnd();
  values[n] = rnd();
  let spread = 1;
  for (let size = n; size > 1; size /= 2) {
    for (let i = 0; i < n; i += size) {
      const mid = i + size / 2;
      values[mid] = (values[i]! + values[i + size]!) / 2 + (rnd() - 0.5) * spread;
    }
    spread *= 0.55;
  }
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const points = values.map((v, i) => {
    const x = (i / n) * width;
    const y = height - height * (base + amplitude * ((v - lo) / (hi - lo || 1)));
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  return `M0,${height} L${points.join(" L")} L${width},${height} Z`;
}

interface Props {
  seed: number;
  palette?: Palette;
  className?: string;
  /** Taller scenes (the hero) get more peaks. */
  detail?: "card" | "hero";
}

export function Mountains({ seed, palette = PALETTES[seed % PALETTES.length]!, className, detail = "card" }: Props) {
  const id = useId();
  const w = 800;
  const h = detail === "hero" ? 420 : 300;
  const levels = detail === "hero" ? 7 : 6;
  return (
    <svg
      className={className}
      viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="xMidYMax slice"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={`${id}-sky`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={palette.sky[1]} />
          <stop offset="1" stopColor={palette.sky[0]} />
        </linearGradient>
      </defs>
      <rect width={w} height={h} fill={`url(#${id}-sky)`} />
      {palette.sun && <circle cx={w * (0.18 + (seed % 5) * 0.14)} cy={h * 0.3} r={h * 0.09} fill={palette.sun} opacity="0.85" />}
      <path d={ridgePath(seed * 3 + 1, w, h, 0.38, 0.46, levels)} fill={palette.layers[0]} />
      <path d={ridgePath(seed * 3 + 2, w, h, 0.22, 0.3, levels)} fill={palette.layers[1]} opacity="0.95" />
      <path d={ridgePath(seed * 3 + 3, w, h, 0.06, 0.18, levels - 1)} fill={palette.layers[2]} />
    </svg>
  );
}

/** The logo mark: a ridge with a snow cap. */
export function LogoMark({ size = 30 }: { size?: number }) {
  return (
    <svg viewBox="0 0 32 32" width={size} height={size} aria-hidden="true" focusable="false">
      <path d="M2 27 L12 9 L17 17 L21 11 L30 27 Z" fill="currentColor" />
      <path d="M12 9 L15 14.5 L13 13.5 L10.5 14.5 Z" fill="#f7f5f0" />
      <path d="M21 11 L23.4 15.2 L21.6 14.4 L19.8 14.6 Z" fill="#f7f5f0" />
    </svg>
  );
}

/** A thin strip of prayer-flag colours (decorative). */
export function PrayerFlags() {
  return (
    <div className="prayer-flags" aria-hidden="true">
      <span />
      <span />
      <span />
      <span />
      <span />
    </div>
  );
}
