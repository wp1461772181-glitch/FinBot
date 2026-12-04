import assert from "node:assert/strict";
import test from "node:test";
import { THEME_COLORS, applyTheme, resolvedTheme, saveTheme, storedTheme } from "../src/theme.mjs";

test("theme choice is stored and resolved to one of two variable sets", () => {
  const data = new Map();
  const storage = { getItem: (k) => data.get(k) ?? null, setItem: (k, v) => data.set(k, v) };
  assert.equal(storedTheme(storage), "system");
  saveTheme("dark", storage);
  assert.equal(storedTheme(storage), "dark");
  saveTheme("system", storage);
  assert.equal(storedTheme(storage), "system");
  saveTheme("neon", storage);
  assert.equal(storedTheme(storage), "system");
  assert.equal(resolvedTheme("system", true), "dark");
  const root = { dataset: {} };
  assert.equal(applyTheme("dark", root, { matches: false }), "dark");
  assert.equal(root.dataset.theme, "dark");
});

test("the browser / status bar colour follows the theme in use", () => {
  const attrs = {};
  const meta = { setAttribute: (k, v) => { attrs[k] = v; } };
  applyTheme("dark", { dataset: {} }, { matches: false }, meta);
  assert.equal(attrs.content, THEME_COLORS.dark);
  applyTheme("system", { dataset: {} }, { matches: false }, meta);
  assert.equal(attrs.content, THEME_COLORS.light);
  assert.doesNotThrow(() => applyTheme("light", { dataset: {} }, { matches: false }, null));
});

test("theme colours are the pages' own backgrounds", async () => {
  const { readFile } = await import("node:fs/promises");
  const tokens = await readFile(new URL("../src/styles/tokens.css", import.meta.url), "utf8");
  const stone = (n) => tokens.match(new RegExp(`--stone-${n}:\\s*(#[0-9a-f]{6})`, "i"))[1].toLowerCase();
  assert.equal(THEME_COLORS.light, stone(50));
  assert.equal(THEME_COLORS.dark, stone(950));
});
