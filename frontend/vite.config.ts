import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "node:path";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    target: "esnext",
    outDir: path.resolve(__dirname, "../src/oas/transport/api/static"),
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8766",
      "/ws": {
        target: "ws://127.0.0.1:8766",
        ws: true,
      },
      "/health": "http://127.0.0.1:8766",
    },
  },
});
