import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";

export default defineConfig({
  plugins: [react()],
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
  },
  build: {
    outDir: resolve(__dirname, "../built"),
    emptyOutDir: true,
    lib: {
      entry: resolve(__dirname, "src/entry.jsx"),
      name: "SeOrchestrationFlow",
      formats: ["es"],
      fileName: () => "orchestration-flow.js",
    },
    rollupOptions: {
      output: {
        assetFileNames: (assetInfo) => {
          if (assetInfo.name && assetInfo.name.endsWith(".css")) {
            return "orchestration-flow.css";
          }
          return "assets/[name]-[hash][extname]";
        },
      },
    },
    cssCodeSplit: false,
  },
});
