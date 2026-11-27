import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const apiTarget = process.env.LAB_API_TARGET ?? "http://127.0.0.1:8780";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/ws": { target: apiTarget, ws: true },
      "/audioseal": { target: apiTarget, ws: true },
      "/health": apiTarget,
    },
  },
});