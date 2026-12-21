import { build } from "esbuild";
import { createHash } from "node:crypto";
import { copyFile } from "node:fs/promises";
import { readFile, writeFile } from "node:fs/promises";

await build({
  entryPoints: ["src/extension.jsx"],
  bundle: true,
  platform: "browser",
  format: "iife",
  target: ["es2018"],
  minify: true,
  loader: { ".css": "text" },
  outfile: "dist/extension-application-forest.js",
  plugins: [{
    name: "argocd-react-global",
    setup(context) {
      context.onResolve({ filter: /^react$/ }, () => ({ path: "react", namespace: "argocd-global" }));
      context.onLoad({ filter: /.*/, namespace: "argocd-global" }, () => ({
        contents: "module.exports = globalThis.React;",
        loader: "js",
      }));
    },
  }],
});

const bundlePath = "dist/extension-application-forest.js";
const installBundlePath = "../../install/application-forest/extension-application-forest.js";
const bundle = await readFile(bundlePath);
const bundleHash = createHash("sha256").update(bundle).digest("hex");
await copyFile(bundlePath, installBundlePath);
const patchPath = "../../install/application-forest/argocd-server-extension-patch.yaml";
const patch = await readFile(patchPath, "utf8");
await writeFile(patchPath, patch.replace(/fuzeone\.io\/application-forest-sha256: "[^"]+"/, `fuzeone.io/application-forest-sha256: "${bundleHash}"`));
