// Checks the built site as an installable app, in a phone-sized Chromium: Chrome's own installability verdict, what the service worker
// keeps, and that the app still opens with the network off.  Serve dist/ first, then:
//   node pwa-check.mjs http://127.0.0.1:4791/ /tmp/offline.png
import { chromium, devices } from "playwright-core";
const url = process.argv[2];
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ ...devices["Pixel 7"] });
const page = await context.newPage();
const fromSw = [];
page.on("response", (r) => { if (r.fromServiceWorker()) fromSw.push(new URL(r.url()).pathname); });
await page.goto(url, { waitUntil: "load" });
await page.waitForFunction(async () => (await navigator.serviceWorker.getRegistration())?.active?.state === "activated", null, { timeout: 15000 });
await page.waitForFunction(() => !!navigator.serviceWorker.controller, null, { timeout: 15000 });
const cdp = await context.newCDPSession(page);
const manifest = await cdp.send("Page.getAppManifest");
const installability = await cdp.send("Page.getInstallabilityErrors");
// A second load is controlled by the worker: the shell is kept, the built files are cached.
await page.reload({ waitUntil: "load" });
await page.waitForTimeout(1500);
const cached = await page.evaluate(async () => Object.fromEntries(await Promise.all((await caches.keys()).map(async (k) => [k, (await (await caches.open(k)).keys()).length]))));
// Offline: the app should still open on its shell.
await context.setOffline(true);
let offline;
try {
  await page.reload({ waitUntil: "load", timeout: 15000 });
  await page.waitForTimeout(2000);
  offline = { title: await page.title(), rootChildren: await page.evaluate(() => document.getElementById("root")?.childElementCount ?? -1),
    text: (await page.evaluate(() => document.body.innerText)).slice(0, 120).replace(/\s+/g, " ") };
} catch (e) { offline = { error: String(e).slice(0, 200) }; }
await page.screenshot({ path: process.argv[3] });
console.log(JSON.stringify({ manifestUrl: manifest.url, manifestErrors: manifest.errors, installabilityErrors: installability.installabilityErrors,
  servedBySw: [...new Set(fromSw)].slice(0, 6), swCount: fromSw.length, cached, offline }, null, 1));
await browser.close();
