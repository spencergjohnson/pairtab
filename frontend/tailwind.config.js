/** @type {import('tailwindcss').Config} */

const SHADES = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950];

function varScale(name) {
  return Object.fromEntries(
    SHADES.map((s) => [s, `rgb(var(--${name}-${s}) / <alpha-value>)`]),
  );
}

const token = (name) => `rgb(var(--${name}-rgb) / <alpha-value>)`;

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        slate: varScale("slate"),
        red: varScale("red"),
        sky: varScale("sky"),
        amber: varScale("amber"),

        bg: token("bg"),
        panel: token("panel"),
        "panel-2": token("panel-2"),
        border: token("border"),
        ink: token("ink"),
        accent: token("accent"),
        ok: token("ok"),
        warn: token("warn"),
        bad: token("bad"),

        free: token("free"),
        busy: token("busy"),
        rec: token("rec"),
        live: token("live"),
      },
      fontFamily: {
        sans: [
          '"Public Sans"',
          "ui-sans-serif",
          "system-ui",
          "-apple-system",
          '"Segoe UI"',
          "sans-serif",
        ],
        mono: [
          "ui-monospace",
          '"JetBrains Mono"',
          "SFMono-Regular",
          "Menlo",
          "Consolas",
          "monospace",
        ],
      },
      boxShadow: {
        glow: "0 0 0 2px rgb(var(--accent-rgb) / 0.35)",
        chrome: "0 1px 2px var(--shadow), 0 0 0 1px rgb(var(--border-rgb) / 0.8)",
      },
    },
  },
  plugins: [],
};
