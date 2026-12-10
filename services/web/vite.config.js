import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Le front parle à l'API via `/api`. En développement, Vite relaie vers l'API FastAPI
// locale (8001 par défaut) ; en production, Caddy sert déjà `/api/*` sur la même origine.
const apiTarget = process.env.VITE_API_TARGET || "http://localhost:8001";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: apiTarget, changeOrigin: true },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
  },
  // Tests de régression (vitest) : environnement DOM pour les composants React.
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{js,jsx}"],
    restoreMocks: true,
  },
});
