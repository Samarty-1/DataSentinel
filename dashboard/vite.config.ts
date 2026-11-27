import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The API runs separately (`datasentinel serve`); the dev server proxies /api to it.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
