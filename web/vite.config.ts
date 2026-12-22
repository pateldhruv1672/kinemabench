import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const target = "http://127.0.0.1:8460";
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../python/kinemabench/static", emptyOutDir: true },
  // The server compares Origin with Host, so the proxy presents its own origin.
  server: {
    proxy: {
      "/api": { target, changeOrigin: true, headers: { origin: target } },
      "/ws": { target, ws: true, changeOrigin: true, headers: { origin: target } },
    },
  },
});
