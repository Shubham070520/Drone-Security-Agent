import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the backend runs on :8000; proxy API calls to it.
// In production FastAPI serves the built files, so no proxy is needed.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/healthz": "http://127.0.0.1:8000",
    },
  },
});
