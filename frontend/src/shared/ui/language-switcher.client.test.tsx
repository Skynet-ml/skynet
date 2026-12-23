/*
 * Opens the language menu in jsdom and drives it with the keyboard.
 * language-switcher.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
const view = dom.window as unknown as Record<string, unknown>;
class Observer {
  observe() {}
  unobserve() {}
  disconnect() {}
}
view.ResizeObserver = Observer;
view.__APP_MESSAGES__ = buildActiveCatalog("en");
Object.assign(globalThis, {
  React,
  window: view,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
for (const name of Object.getOwnPropertyNames(view)) {
  if (name in globalThis) continue;
  Object.defineProperty(globalThis, name, { configurable: true, get: () => view[name] });
}
dom.window.Element.prototype.scrollIntoView = () => {};

const { createRoot } = await import("react-dom/client");
const { LOCALES, LOCALE_COOKIE, LOCALE_REGISTRY } = await import("@/shared/lib/locale");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { LanguageSwitcher } = await import("./language-switcher");

after(() => dom.window.close());

void test("one row is lit, and Enter picks that row", async () => {
  document.cookie = `${LOCALE_COOKIE}=en;path=/`;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <LanguageSwitcher />
      </LocaleProvider>,
    ),
  );
  await React.act(async () => container.querySelector("button")!.click());

  const rows = () => [...document.querySelectorAll<HTMLElement>('[role="option"]')];
  // Indexes, as a failed comparison of DOM nodes prints the whole React graph.
  const lit = () =>
    rows().flatMap((row, index) => (row.getAttribute("aria-selected") === "true" ? [index] : []));
  const press = (key: string) =>
    React.act(async () => {
      document
        .querySelector("input")!
        .dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
        );
    });
  const [auto, , second] = rows();
  assert.equal(rows().length, LOCALES.length + 1);
  assert.deepEqual(lit(), [1]);

  // The pointer lights "auto", and the arrows go on from there.
  await React.act(async () => {
    auto!.dispatchEvent(new dom.window.MouseEvent("mousemove", { bubbles: true }));
  });
  assert.deepEqual(lit(), [0]);
  await press("ArrowDown");
  assert.deepEqual(lit(), [1]);
  await press("ArrowUp");
  await press("ArrowUp");
  assert.deepEqual(lit(), [0]);

  // Tab focus lights the row it is on.
  await React.act(async () => second!.focus());
  assert.deepEqual(lit(), [2]);
  assert.match(second!.textContent!, new RegExp(LOCALE_REGISTRY[LOCALES[1]!].nativeName));

  // Enter on a search with no result does not press the hidden "auto" row.
  const type = (value: string) =>
    React.act(async () => {
      const input = document.querySelector("input")!;
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        value,
      );
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  await type("zzzz");
  assert.equal(rows().length, 0);
  await press("ArrowDown");
  await press("Enter");
  assert.match(document.cookie, new RegExp(LOCALE_COOKIE));
  await type("");

  await React.act(async () => rows()[0]!.focus());
  assert.match(document.cookie, new RegExp(LOCALE_COOKIE));
  await press("Enter");
  assert.doesNotMatch(document.cookie, new RegExp(LOCALE_COOKIE));

  await React.act(async () => root.unmount());
});
