/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
    "../remotion/src/**/*.{js,ts,jsx,tsx}"
  ],
  theme: {
    extend: {
      colors: {
        dark: {
          bg: "#09090B",
          surface: "#111113",
          control: "#18181B",
          hover: "#202024",
          border: "rgba(255, 255, 255, 0.08)",
          borderActive: "rgba(255, 255, 255, 0.18)",
          textPrimary: "#F4F4F5",
          textMuted: "#8E8E93",
          textDimmed: "#52525B",
        },
        accent: {
          DEFAULT: "#F59E0B",
          hover: "#D97706",
          dim: "rgba(245, 158, 11, 0.15)",
        },
        qa: {
          pass: "#10B981",
          warn: "#EF4444",
        }
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['JetBrains Mono', 'Consolas', 'monospace'],
      }
    },
  },
  plugins: [],
}
