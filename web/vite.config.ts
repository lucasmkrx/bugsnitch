import { defineConfig } from "vite";
import { fileURLToPath } from "node:url";
import { discoveryTags, publicPages } from "./src/home/discovery.ts";

const entry = (path: string) =>
  fileURLToPath(new URL(`.${path}index.html`, import.meta.url));

export default defineConfig({
  plugins: [
    {
      name: "bugsnitch-public-pages",
      transformIndexHtml(_, context) {
        return discoveryTags(context.path.replace(/index\.html$/, ""));
      },
    },
  ],
  build: {
    rollupOptions: {
      input: {
        ...Object.fromEntries(
          publicPages.map(({ path }) => [
            path.slice(1, -1) || "homepage",
            entry(path),
          ]),
        ),
        workspace: entry("/app/"),
      },
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: { "/api": { target: "http://127.0.0.1:8787" } },
  },
});
