/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        // Reconix design system (Documents/logo/DESIGN.md, tokens.css)
        ground: "#060A08", // page background
        surface: "#0D1310", // cards, panes
        brand: { DEFAULT: "#2ACC4A", hi: "#4ADB66", ink: "#04140A" },
      },
      fontFamily: {
        sans: ["Figtree", "ui-sans-serif", "system-ui", "sans-serif"],
        display: ["Sora", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["Martian Mono", "ui-monospace", "Consolas", "monospace"],
      },
    },
  },
  plugins: [],
}
