import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // noVNC uses top-level await; Vite's default target crashes on it.
  build: {
    target: "es2022",
  },
  esbuild: {
    target: "es2022",
  },
  optimizeDeps: {
    esbuildOptions: {
      target: "es2022",
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/v1": {
        target: "http://localhost:9100",
        changeOrigin: true,
        ws: true,
      },
      "/health": "http://localhost:9100",
      "/ready": "http://localhost:9100",
      // API unless Accept is text/html.
      "^/settings$": {
        target: "http://localhost:9100",
        bypass: (req) =>
          req.headers.accept?.includes("text/html") ? "/index.html" : undefined,
      },
    },
  },
});
