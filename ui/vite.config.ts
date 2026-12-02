import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// base "./": the app is served from https://storage.googleapis.com/<bucket>/, not from the root.
// 2 pages: the test UI (index.html) and the REST API documentation (api.html, Swagger UI).
export default defineConfig({
  base: "./",
  plugins: [react()],
  // Swagger UI is about 1.6 MB; it loads only on api.html.
  build: { chunkSizeWarningLimit: 2000, rollupOptions: { input: { index: "index.html", api: "api.html" } } },
});
