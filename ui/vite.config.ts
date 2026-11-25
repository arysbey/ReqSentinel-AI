import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  base: "/",
  plugins: [react()],
  // The only chunk above the default 500 kB is Graph3D (three.js), loaded lazily when the 3D view is opened;
  // the main bundle stays well below this limit, so the warning would only repeat a known, deliberate split.
  build: { outDir: "dist", emptyOutDir: true, assetsDir: "assets", sourcemap: false, chunkSizeWarningLimit: 650 },
  server: { host: "127.0.0.1", port: 5173, proxy: { "/api": "http://127.0.0.1:8765" } },
});
