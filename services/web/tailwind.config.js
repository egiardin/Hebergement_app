/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        forest: "#568B47",
        "forest-dark": "#103d2c",
        ink: "#252722",
        muted: "#656e65",
        cream: "#f6faf7",
        soft: "#eaf3ed",
        line: "#eaeae5",
        "border-nav": "#ebf0ed",
        "border-input": "#e5e6de",
        "surface-warm": "#fdfdfb",
        "surface-card": "#fafcfb",
        "status-ok": "#369a63",
        "status-ok-bg": "#ebf3ef",
        "status-warn": "#a16207",
        "status-warn-bg": "#fef9c3",
        "status-err": "#b91c1c",
        "status-err-bg": "#fee2e2",
      },
      fontFamily: {
        sans: ["'DM Sans'", "Arial", "sans-serif"],
      },
      borderRadius: {
        input: "10px",
        card: "22px",
        nav: "23px",
        modal: "24px",
      },
      boxShadow: {
        nav: "0 3px 3px #25272204, 0 12px 35px #25272205",
        card: "0 12px 40px #25272204",
        chat: "0 3px 0 #e7eeea4d, 0 18px 55px #2870490b",
        primary: "0 4px 0 #41b87730, 0 7px 18px #61c89014",
        hover: "0 7px 16px #25272218",
      },
    },
  },
  plugins: [],
};
