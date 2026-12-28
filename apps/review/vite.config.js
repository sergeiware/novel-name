import { resolve } from "node:path";
import { loadDeclaration } from "@tailnet-app-kit/core/declaration";
import { memberConfig } from "@tailnet-app-kit/core/vite";

const root = import.meta.dirname;
const declaration = resolve(root, "webapp.toml");
const parsed = loadDeclaration(declaration);
export default {
  ...memberConfig({ root, declaration, apiPort: Number(process.env.TAILNET_APP_PORT ?? 8525) }),
  root,
  build: { outDir: "dist", emptyOutDir: true },
  define: {
    __LIVE_OPTIONS__: JSON.stringify({
      pollIntervalSeconds: parsed.poll_interval_seconds,
      maxBackoffSeconds: parsed.max_backoff_seconds,
    }),
  },
};
