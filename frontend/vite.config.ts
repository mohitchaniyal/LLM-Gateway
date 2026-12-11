import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Served by FastAPI under /ui. In dev, `npm run dev` proxies API calls to
// the gateway on :8000.
export default defineConfig({
  base: "/ui/",
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/v1": "http://localhost:8000",
      "/api": "http://localhost:8000",
    },
  },
});
