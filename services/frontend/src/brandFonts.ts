// The worker's bundled brand fonts (worker/assets/fonts), loaded here only so the Shop
// page can preview font pairings in the real faces. Latin subset, the weights the
// worker renders with; the browser downloads a file only when a preview uses it.
import "@fontsource/anton/latin-400.css";
import "@fontsource/baloo-2/latin-800.css";
import "@fontsource/bebas-neue/latin-400.css";
import "@fontsource/caveat/latin-700.css";
import "@fontsource/dm-serif-display/latin-400.css";
import "@fontsource/inter/latin-400.css";
import "@fontsource/inter/latin-800.css";
import "@fontsource/montserrat/latin-500.css";
import "@fontsource/montserrat/latin-800.css";
import "@fontsource/nunito/latin-400.css";
import "@fontsource/nunito/latin-800.css";
import "@fontsource/playfair-display/latin-900.css";
import "@fontsource/poppins/latin-400.css";
import "@fontsource/poppins/latin-800.css";
import "@fontsource/space-grotesk/latin-700.css";

import type { CSSProperties } from "react";

// Mirrors worker/renderers/fonts.py: the heaviest real weight, capitals for the
// condensed faces, so the preview matches what gets rendered.
const HEADLINE_WEIGHT: Record<string, number> = {
  Poppins: 800, Inter: 800, Montserrat: 800, Nunito: 800, "Space Grotesk": 700, "Baloo 2": 800,
  Anton: 400, "Bebas Neue": 400, "Playfair Display": 900, "DM Serif Display": 400, Caveat: 700,
};
const UPPERCASE = new Set(["Anton", "Bebas Neue"]);

export function headlineStyle(family: string): CSSProperties {
  return {
    fontFamily: `"${family}", system-ui, sans-serif`,
    fontWeight: HEADLINE_WEIGHT[family] ?? 800,
    textTransform: UPPERCASE.has(family) ? "uppercase" : "none",
    letterSpacing: UPPERCASE.has(family) ? "0.01em" : "-0.02em",
    lineHeight: UPPERCASE.has(family) ? 0.95 : 1.04,
  };
}

export function bodyStyle(family: string): CSSProperties {
  return { fontFamily: `"${family}", system-ui, sans-serif`, fontWeight: 400 };
}

// WCAG 2 contrast, as in worker/renderers/palette.py.
function luminance(hex: string): number {
  const v = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const [r, g, b] = v.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

export function readableOn(background: string): string {
  return contrast("#FFFFFF", background) >= contrast("#1A1A1A", background) ? "#FFFFFF" : "#1A1A1A";
}
