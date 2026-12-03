#!/usr/bin/env node
// Pixel diff between a design export and the rendered page, using only
// Playwright: the screenshot is taken with Chromium and compared on a canvas
// inside the same browser (no pixelmatch / pngjs).
//
// Usage:
//   node visual-diff.mjs --url <url> --design <png> [--width <css px>]
//     [--threshold <% of pixels, default 0 = identical>] [--tolerance <0-255, default 16>]
//     [--out <dir, default .ui-verify>] [--resolve-from <dir with node_modules>]
//     [--wait-for <css selector>]
//
// The viewport width comes from --width, else from the file name
// (`login@390.png`), else from the image width. An image wider than the viewport
// (a 2x export) sets deviceScaleFactor accordingly.
// Prints one JSON object. Exit 0 = PASS, 1 = FAIL, 2 = could not run.

import { createRequire } from "node:module";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { parseArgs } from "node:util";

const { values: args } = parseArgs({
  options: {
    url: { type: "string" },
    design: { type: "string" },
    width: { type: "string" },
    threshold: { type: "string", default: "0" },
    tolerance: { type: "string", default: "16" },
    out: { type: "string", default: ".ui-verify" },
    "resolve-from": { type: "string", default: process.cwd() },
    "wait-for": { type: "string" },
  },
});

const fail = (message) => {
  console.log(JSON.stringify({ verdict: "ERROR", error: message }, null, 2));
  process.exit(2);
};

if (!args.url || !args.design) fail("--url and --design are required");

const loadChromium = () => {
  const require = createRequire(path.join(path.resolve(args["resolve-from"]), "noop.js"));
  for (const name of ["playwright", "@playwright/test", "playwright-core"]) {
    try {
      return require(name).chromium;
    } catch {
      // try the next package name
    }
  }
  return fail(
    "Playwright not found. Run: npm i -D playwright && npx playwright install chromium " +
      "(or pass --resolve-from <dir containing node_modules/playwright>)",
  );
};

const chromium = loadChromium();
const designPath = path.resolve(args.design);
const designPng = await readFile(designPath).catch(() => fail(`cannot read ${designPath}`));
const name = path.basename(designPath, path.extname(designPath));
const outDir = path.resolve(args.out);
await mkdir(outDir, { recursive: true });

const browser = await chromium.launch();
try {
  await compare();
} catch (error) {
  await browser.close();
  fail(error instanceof Error ? error.message : String(error));
} finally {
  await browser.close();
}

async function compare() {
  const page = await browser.newPage();
  const designDataUrl = `data:image/png;base64,${designPng.toString("base64")}`;

  // Read the design's pixel size with the browser itself.
  const design = await page.evaluate(async (src) => {
    const img = new Image();
    img.src = src;
    await img.decode().catch(() => {
      throw new Error("design is not a decodable image");
    });
    return { width: img.naturalWidth, height: img.naturalHeight };
  }, designDataUrl);

  const fromName = /@(\d+)(?:x\d+)?$/.exec(name)?.[1];
  const width = Number(args.width ?? fromName ?? design.width);
  const scale = Math.max(1, Math.round(design.width / width));
  const context = await browser.newContext({
    viewport: { width, height: Math.round(design.height / scale) },
    deviceScaleFactor: scale,
    reducedMotion: "reduce",
  });
  const app = await context.newPage();
  const consoleErrors = [];
  app.on("console", (msg) => msg.type() === "error" && consoleErrors.push(msg.text()));
  app.on("pageerror", (err) => consoleErrors.push(err.message));

  const response = await app.goto(args.url, { waitUntil: "networkidle" });
  if (args["wait-for"]) await app.waitForSelector(args["wait-for"]);
  await app.evaluate(() => document.fonts.ready);
  const actualPng = await app.screenshot({ fullPage: true, animations: "disabled" });
  const actualPath = path.join(outDir, `${name}.actual.png`);
  await writeFile(actualPath, actualPng);

  const result = await page.evaluate(
    async ({ a, b, tolerance }) => {
      const load = async (src) => {
        const img = new Image();
        img.src = src;
        await img.decode();
        return img;
      };
      const [ia, ib] = await Promise.all([load(a), load(b)]);
      const w = Math.max(ia.width, ib.width);
      const h = Math.max(ia.height, ib.height);
      const pixels = (img) => {
        const canvas = new OffscreenCanvas(w, h);
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0);
        return ctx.getImageData(0, 0, w, h).data;
      };
      const da = pixels(ia);
      const db = pixels(ib);
      const out = new OffscreenCanvas(w, h);
      const octx = out.getContext("2d");
      const diff = octx.createImageData(w, h);
      let changed = 0;
      for (let i = 0; i < da.length; i += 4) {
        const delta = Math.max(
          Math.abs(da[i] - db[i]),
          Math.abs(da[i + 1] - db[i + 1]),
          Math.abs(da[i + 2] - db[i + 2]),
          Math.abs(da[i + 3] - db[i + 3]),
        );
        if (delta > tolerance) {
          changed += 1;
          diff.data.set([255, 0, 64, 255], i);
        } else {
          // faded grayscale of the design for context
          const gray = 200 + ((da[i] + da[i + 1] + da[i + 2]) / 3) * 0.2;
          diff.data.set([gray, gray, gray, 255], i);
        }
      }
      octx.putImageData(diff, 0, 0);
      const blob = await out.convertToBlob({ type: "image/png" });
      const dataUrl = await new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.readAsDataURL(blob);
      });
      return {
        design: [ia.width, ia.height],
        actual: [ib.width, ib.height],
        changed,
        total: w * h,
        diffPng: dataUrl.split(",")[1],
      };
    },
    {
      a: designDataUrl,
      b: `data:image/png;base64,${actualPng.toString("base64")}`,
      tolerance: Number(args.tolerance),
    },
  );

  const diffPath = path.join(outDir, `${name}.diff.png`);
  await writeFile(diffPath, Buffer.from(result.diffPng, "base64"));
  // ponytail: per-pixel channel delta; font antialiasing differs across OSes,
  // so raise --tolerance/--threshold or pin fonts in CI if it flags noise.
  const percent = (result.changed / result.total) * 100;
  const sizeMatch = result.design.join("x") === result.actual.join("x");
  const pass = sizeMatch && percent <= Number(args.threshold);

  console.log(
    JSON.stringify(
      {
        verdict: pass ? "PASS" : "FAIL",
        url: args.url,
        httpStatus: response?.status() ?? null,
        viewport: { width, deviceScaleFactor: scale },
        design: { path: designPath, size: result.design },
        actual: { path: actualPath, size: result.actual },
        diff: { path: diffPath, changedPixels: result.changed, percent: +percent.toFixed(4) },
        sizeMatch,
        threshold: Number(args.threshold),
        tolerance: Number(args.tolerance),
        consoleErrors,
      },
      null,
      2,
    ),
  );
  process.exitCode = pass ? 0 : 1;
}
