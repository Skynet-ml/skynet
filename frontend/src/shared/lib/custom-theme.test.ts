import assert from "node:assert/strict";
import { test } from "node:test";

import {
  CUSTOM_THEME_INIT_SCRIPT,
  CUSTOM_THEME_STORAGE_KEY,
  CUSTOM_THEME_VARS,
  applyCustomTheme,
  buildCustomTheme,
  parseCustomTheme,
} from "./custom-theme.ts";

const ocean = {
  label: "Ocean",
  only: null,
  contrast: "normal",
  light: { "--background": "#f5efe6", "--foreground": "#102a43", "--primary": "#e4572e" },
  dark: { "--background": "#0b1d33", "--foreground": "#f1e9da" },
};

test("a valid theme builds one rule for each mode", () => {
  const built = buildCustomTheme(ocean, CUSTOM_THEME_VARS);
  assert.ok(built);
  assert.equal(
    built.css,
    "html[data-custom-theme]:not(.dark),html[data-custom-theme]:not(.dark) .app-own-colors{--background:#f5efe6;--foreground:#102a43;--primary:#e4572e;}" +
      "html[data-custom-theme].dark,html[data-custom-theme].dark .app-own-colors{--background:#0b1d33;--foreground:#f1e9da;}",
  );
  assert.deepEqual(built.theme, ocean);
});

test("a one-mode theme builds only that mode", () => {
  const built = buildCustomTheme({ ...ocean, light: null, only: "dark" }, CUSTOM_THEME_VARS);
  assert.equal(
    built?.css,
    "html[data-custom-theme].dark,html[data-custom-theme].dark .app-own-colors{--background:#0b1d33;--foreground:#f1e9da;}",
  );
  assert.equal(built?.theme.only, "dark");
});

test("keys outside the allow list are refused", () => {
  assert.equal(parseCustomTheme({ ...ocean, light: { "--composer-send": "#000000" } }), null);
  assert.equal(parseCustomTheme({ ...ocean, light: { "color}body{x": "#000000" } }), null);
  assert.equal(CUSTOM_THEME_VARS.includes("--composer-send"), false);
});

test("values that are not 6-digit hex are refused", () => {
  for (const value of ["red", "#fff", "#12345678", "#12345g", "#123456;}html{x:1", 123456]) {
    assert.equal(
      parseCustomTheme({ ...ocean, dark: { "--background": value } }),
      null,
      String(value),
    );
  }
});

test("bad shapes are refused", () => {
  assert.equal(parseCustomTheme(null), null);
  assert.equal(parseCustomTheme("theme"), null);
  assert.equal(parseCustomTheme([]), null);
  assert.equal(parseCustomTheme({ ...ocean, light: null, dark: null }), null);
  assert.equal(parseCustomTheme({ ...ocean, light: {} }), null);
  assert.equal(parseCustomTheme({ ...ocean, only: "sepia" }), null);
  assert.equal(parseCustomTheme({ ...ocean, contrast: "max" }), null);
  assert.equal(parseCustomTheme({ ...ocean, label: "x".repeat(65) }), null);
});

function fakePage(stored: string | null) {
  const attrs: Record<string, string> = {};
  const classes = new Set<string>();
  const appended: { id: string; textContent: string }[] = [];
  const root = {
    style: {} as Record<string, string>,
    classList: {
      toggle: (name: string, on: boolean) => (on ? classes.add(name) : classes.delete(name)),
    },
    setAttribute: (name: string, value: string) => {
      attrs[name] = value;
    },
  };
  const scope = {
    localStorage: { getItem: (key: string) => (key === CUSTOM_THEME_STORAGE_KEY ? stored : null) },
    document: {
      documentElement: root,
      createElement: () => ({ id: "", textContent: "" }),
      head: { appendChild: (el: { id: string; textContent: string }) => appended.push(el) },
    },
  };
  return { scope, attrs, classes, appended, root };
}

function runInit(stored: string | null) {
  const page = fakePage(stored);
  new Function("localStorage", "document", CUSTOM_THEME_INIT_SCRIPT)(
    page.scope.localStorage,
    page.scope.document,
  );
  return page;
}

test("the head script paints a cached theme before first render", () => {
  const page = runInit(JSON.stringify({ ...ocean, only: "dark" }));
  assert.equal(page.appended.length, 1);
  assert.equal(page.appended[0].id, "app-custom-theme");
  assert.match(
    page.appended[0].textContent,
    /html\[data-custom-theme\]\.dark \.app-own-colors\{--background:#0b1d33;/,
  );
  assert.equal(page.attrs["data-custom-theme"], "");
  assert.equal(page.classes.has("dark"), true);
  assert.equal(page.root.style.colorScheme, "dark");
});

test("the head script ignores a missing, broken or unsafe cache", () => {
  for (const stored of [
    null,
    "not json",
    JSON.stringify({ ...ocean, light: { "--background": "url(x)" } }),
  ]) {
    const page = runInit(stored);
    assert.equal(page.appended.length, 0);
    assert.equal("data-custom-theme" in page.attrs, false);
  }
});

test("applying sets the style and attribute live, and null removes both", () => {
  const attrs = new Set<string>();
  const nodes = new Map<string, { id: string; textContent: string; remove: () => void }>();
  const fake = {
    documentElement: {
      setAttribute: (name: string) => attrs.add(name),
      removeAttribute: (name: string) => attrs.delete(name),
    },
    getElementById: (id: string) => nodes.get(id) ?? null,
    createElement: () => {
      const el = { id: "", textContent: "", remove: () => nodes.delete(el.id) };
      return el;
    },
    head: {
      appendChild: (el: { id: string; textContent: string; remove: () => void }) =>
        nodes.set(el.id, el),
    },
  };
  const saved = (globalThis as { document?: unknown }).document;
  (globalThis as { document?: unknown }).document = fake;
  try {
    applyCustomTheme(parseCustomTheme(ocean));
    assert.equal(attrs.has("data-custom-theme"), true);
    assert.match(nodes.get("app-custom-theme")?.textContent ?? "", /--primary:#e4572e;/);
    applyCustomTheme(parseCustomTheme({ ...ocean, light: null }));
    assert.equal(nodes.size, 1);
    assert.doesNotMatch(nodes.get("app-custom-theme")?.textContent ?? "", /--primary/);
    applyCustomTheme(null);
    assert.equal(nodes.size, 0);
    assert.equal(attrs.has("data-custom-theme"), false);
  } finally {
    (globalThis as { document?: unknown }).document = saved;
  }
});
