import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The app only ever calls the relative path /api/v1. In development Vite forwards it
// to the API gateway; in the container nginx does the same (docker/nginx.conf). The
// browser therefore talks to a single origin: no CORS configuration anywhere.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: process.env.API_URL ?? "http://localhost:8000", changeOrigin: false },
    },
  },
});
