#!/usr/bin/env node
/**
 * Node.js build toolchain for the H.E.R.B.I.E dashboard.
 *
 *   node scripts/build_dashboard.mjs           # build assets into app/static
 *   node scripts/build_dashboard.mjs --check   # type/parse check, write nothing
 *
 * Outputs (all self-hosted, CSP-safe, no CDN):
 *   - app/static/js/herbie-3d.js   (Three.js scene + tilt/aurora, bundled)
 *   - app/static/js/herbie.js      (shared dashboard helpers, bundled)
 *   - app/static/css/herbie.css    (design system + @font-face, minified)
 *   - app/static/fonts/*.woff2     (Vazirmatn Variable + Lalezar, OFL)
 */

import { copyFile, mkdir, readFile, stat } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const CHECK = process.argv.includes("--check");

const FONT_FILES = [
  [
    "node_modules/@fontsource-variable/vazirmatn/files/vazirmatn-arabic-wght-normal.woff2",
    "vazirmatn-arabic-wght-normal.woff2",
  ],
  [
    "node_modules/@fontsource-variable/vazirmatn/files/vazirmatn-latin-wght-normal.woff2",
    "vazirmatn-latin-wght-normal.woff2",
  ],
  [
    "node_modules/@fontsource/lalezar/files/lalezar-arabic-400-normal.woff2",
    "lalezar-arabic-400-normal.woff2",
  ],
  [
    "node_modules/@fontsource/lalezar/files/lalezar-latin-400-normal.woff2",
    "lalezar-latin-400-normal.woff2",
  ],
  [
    "node_modules/@fontsource-variable/vazirmatn/LICENSE",
    "LICENSE-vazirmatn.txt",
  ],
  ["node_modules/@fontsource/lalezar/LICENSE", "LICENSE-lalezar.txt"],
];

async function syncFonts() {
  const outDir = resolve(ROOT, "app/static/fonts");
  if (!CHECK) await mkdir(outDir, { recursive: true });
  for (const [source, target] of FONT_FILES) {
    const src = resolve(ROOT, source);
    const dest = resolve(outDir, target);
    if (CHECK) {
      await stat(src);
      if (!target.endsWith(".txt")) await stat(dest).catch(() => {
        throw new Error(`Missing built font ${dest}; run npm run build first`);
      });
    } else {
      await copyFile(src, dest);
    }
  }
}

async function buildJs(entry, outfile) {
  const result = await esbuild.build({
    absWorkingDir: ROOT,
    entryPoints: [entry],
    outfile,
    bundle: true,
    minify: !CHECK,
    format: "iife",
    platform: "browser",
    target: ["es2019"],
    charset: "utf8",
    legalComments: "none",
    logLevel: "silent",
    write: !CHECK,
  });
  if (CHECK) {
    const bytes = (result.outputFiles?.[0]?.contents?.length ?? 0);
    if (!bytes) throw new Error(`esbuild produced no output for ${entry}`);
    console.log(`  ok  ${entry} (${bytes} bytes)`);
  } else {
    const info = await stat(resolve(ROOT, outfile));
    console.log(`  ->  ${outfile} (${info.size} bytes)`);
  }
}

async function buildCss() {
  const entry = "web/css/herbie.css";
  const outfile = "app/static/css/herbie.css";
  // Font URLs are site-absolute (/static/fonts/…) because the CSS lives at
  // /static/css/herbie.css and the font files at /static/fonts/. Mark them
  // external so esbuild leaves them untouched instead of resolving them
  // from the filesystem root.
  const keepStaticUrls = {
    name: "keep-static-urls",
    setup(build) {
      build.onResolve({ filter: /^\/static\// }, (args) => ({
        path: args.path,
        external: true,
      }));
    },
  };
  const result = await esbuild.build({
    absWorkingDir: ROOT,
    entryPoints: [entry],
    outfile,
    bundle: true,
    minify: !CHECK,
    loader: { ".woff2": "file", ".woff": "file" },
    charset: "utf8",
    legalComments: "none",
    logLevel: "silent",
    write: !CHECK,
    plugins: [keepStaticUrls],
  });
  if (CHECK) {
    const bytes = (result.outputFiles?.[0]?.contents?.length ?? 0);
    if (!bytes) throw new Error("esbuild produced no CSS output");
    console.log(`  ok  ${entry} (${bytes} bytes)`);
  } else {
    const info = await stat(resolve(ROOT, outfile));
    console.log(`  ->  ${outfile} (${info.size} bytes)`);
  }
}

async function main() {
  console.log(`${CHECK ? "Checking" : "Building"} H.E.R.B.I.E dashboard assets...`);
  await syncFonts();
  await buildCss();
  await buildJs("web/js/herbie.js", "app/static/js/herbie.js");
  await buildJs("web/js/herbie-3d.js", "app/static/js/herbie-3d.js");
  if (CHECK) {
    const pkg = JSON.parse(await readFile(resolve(ROOT, "package.json"), "utf8"));
    console.log(`  ok  package ${pkg.name}@${pkg.version}`);
  }
  console.log("Done.");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
