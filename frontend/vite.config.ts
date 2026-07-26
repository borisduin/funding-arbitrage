import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";
import path from "node:path";

// API target resolution.
// - prod docker-compose: service is named `arbitrage-backend`. Used as the
//   default so a fresh checkout with no env works for production deploys.
// - dev docker-compose (-f docker-compose.dev.yml): the service is `backend`
//   (default) and `API_TARGET` is set in the compose file's frontend env.
// - bare `npm run dev` (no compose): set API_TARGET=http://localhost:8000
//   if you want to run the backend outside compose while you iterate on UI.
const apiTarget = (process.env.API_TARGET ?? "http://arbitrage-backend:8000").replace(/\/+$/, "");
const wsTarget = apiTarget.replace(/^http/, "ws");

export default defineConfig({
  plugins: [svelte()],
  resolve: {
    alias: {
      $lib: path.resolve(__dirname, "src/lib"),
    },
  },
  server: {
    proxy: {
      "/api": {
        target: apiTarget,
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, ""),
      },
      "/ws": {
        target: wsTarget,
        ws: true,
        changeOrigin: true,
      },
    },
  },
  build: {
    target: "es2020",
    sourcemap: true,
    rollupOptions: { output: { manualChunks: { vendor: ["svelte", "lucide-svelte"] } } },
  },
});
