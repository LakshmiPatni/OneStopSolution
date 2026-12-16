import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// start.bat writes the port the backend actually started on (8000, or the next free one) to .backend-port.
// Forward /api calls there so the browser never hits CORS issues in dev.
const here = path.dirname(fileURLToPath(import.meta.url));
const portFile = path.join(here, ".backend-port");
const backendPort = fs.existsSync(portFile) ? fs.readFileSync(portFile, "utf8").trim() || "8000" : "8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": `http://localhost:${backendPort}`,
    },
  },
});
