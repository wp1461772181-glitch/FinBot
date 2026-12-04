// Draws the app icons in public/ (icon-192, icon-512, icon-maskable-512) from favicon.svg on white, like apple-touch-icon.png.
// The maskable one keeps the drawing inside the centre circle Android may crop to.  From this folder:
//   node render-icons.mjs ../../public/favicon.svg ../../public
import { chromium } from "playwright-core";
import fs from "node:fs";
const [svgPath, outDir] = process.argv.slice(2);
const svg = fs.readFileSync(svgPath, "utf8");
const data = "data:image/svg+xml;base64," + Buffer.from(svg).toString("base64");
const jobs = [["icon-192.png", 192, 0.06], ["icon-512.png", 512, 0.06], ["icon-maskable-512.png", 512, 0.20]];
const browser = await chromium.launch({ headless: true, args: ["--force-color-profile=srgb"] });
for (const [name, size, pad] of jobs) {
  const page = await browser.newPage({ viewport: { width: size, height: size }, deviceScaleFactor: 1 });
  const inner = Math.round(size * (1 - 2 * pad));
  await page.setContent(`<html><body style="margin:0;width:${size}px;height:${size}px;background:#ffffff;display:flex;align-items:center;justify-content:center"><img src="${data}" style="width:${inner}px;height:${inner}px"></body></html>`);
  await page.waitForFunction(() => document.images[0].complete);
  await page.screenshot({ path: `${outDir}/${name}`, omitBackground: false });
  await page.close();
}
await browser.close();
