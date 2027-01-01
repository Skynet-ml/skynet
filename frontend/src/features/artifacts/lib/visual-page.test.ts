import assert from "node:assert/strict";
import { test } from "node:test";

import { appVariables, clampHeight, fitHeight, pictureTheme, readPageMessage } from "./visual-page.ts";

void test("a page takes the height that was measured nearest its width", () => {
  assert.equal(fitHeight({ height: 300, heights: [] }, 500), 300);
  assert.equal(fitHeight({ height: 300, heights: [[700, 420]] }, 700), 420);
});

void test("a height stays in its limits", () => {
  assert.equal(clampHeight(10, 80, 2000), 80);
  assert.equal(clampHeight(99999, 80, 2000), 2000);
  assert.equal(clampHeight(100.4, 80, 2000) % 1, 0);
});

void test("only a size and a web link of a page are read", () => {
  const size = (height: unknown) => ({ jsonrpc: "2.0", method: "ui/notifications/size-changed", params: { height } });
  const link = (url: unknown) => ({ jsonrpc: "2.0", id: 1, method: "ui/open-link", params: { url } });
  assert.deepEqual(readPageMessage(size(200)), { kind: "size", height: 200 });
  assert.equal(readPageMessage(link("https://a.test/"))?.kind, "link");
  for (const bad of [null, "x", {}, size("200"), size(Number.NaN), link("javascript:alert(1)"), link("file:///etc/hosts"), link(4)])
    assert.equal(readPageMessage(bad), null);
});

void test("an app gets the colors that the theme has", () => {
  const values = Object.values(appVariables(() => "red"));
  assert.ok(values.length > 0);
});

void test("the picture of a page gets only the colors that T3 takes", () => {
  const values: Record<string, string> = {
    "--background": " #1d1b1b ",
    "--ring": "oklch(0.7 0.1 250 / 40%)",
    "--card": "color-mix(in srgb, red, blue)",
    "--radius": "red",
    "--font-sans": "serif",
  };
  assert.deepEqual(pictureTheme(true, (name) => values[name] ?? ""), {
    appearance: "dark",
    colors: { "--background": "#1d1b1b", "--ring": "oklch(0.7 0.1 250 / 40%)" },
  });
  const all = pictureTheme(false, () => "red");
  assert.equal(all.appearance, "light");
  assert.ok(Object.keys(all.colors).length <= 48, "T3 takes 48 colors at most");
});
