/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        baymax: {
          bg: "#090d16",
          surface: "#0f1624",
          card: "#141d2f",
          border: "#1e2b45",
          accent: "#3b82f6",
          accentMuted: "#1d4ed8",
          text: "#f1f5f9",
          muted: "#94a3b8",
        }
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'Roboto', 'sans-serif'],
        mono: ['JetBrains Mono', 'Fira Code', 'Consolas', 'monospace'],
      }
    },
  },
  plugins: [],
}
