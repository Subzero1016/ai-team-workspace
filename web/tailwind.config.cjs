module.exports = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  corePlugins: { preflight: false },
  theme: { extend: { colors: {
    primary: { DEFAULT: "#14645a", foreground: "#ffffff" }, destructive: { DEFAULT: "#ad2444", foreground: "#ffffff" },
    secondary: { DEFAULT: "#edf4f8", foreground: "#182433" }, accent: { DEFAULT: "#dcefe9", foreground: "#182433" },
    input: "#dce4ec", background: "#ffffff", ring: "#297f75",
  } } },
};
