/*
 * Mounts the version slider in an RTL (Hebrew) jsdom page.
 * timeline-scrubber.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html lang="he" dir="rtl"><body></body></html>', {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
const { setClientLocale } = await import("@/shared/lib/runtime-locale");
const { TimelineScrubber } = await import("./TimelineScrubber");

setClientLocale("he");
after(() => dom.window.close());

void test("in an RTL page the slider runs left to right, and only its label follows the page", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const values: Array<number | null> = [];
  await React.act(async () =>
    root.render(
      <TimelineScrubber
        max={3}
        value={1}
        onChange={(next) => values.push(next)}
        isLive={false}
        label="Version"
        stepText={(step) => `Version ${step}`}
        liveText="Live"
      />,
    ),
  );
  const slider = container.querySelector<HTMLElement>('[role="slider"]')!;
  assert.equal(slider.closest("[dir]")?.getAttribute("dir"), "ltr", container.innerHTML);
  const label = [...container.querySelectorAll("span")].find((s) => s.textContent === "Version")!;
  assert.equal(label.closest("[dir]")?.getAttribute("dir"), "rtl");

  // Step 0 sits at the left edge and the last step at the right edge, like the chart.
  const ticks = [...slider.querySelectorAll<HTMLElement>('span[aria-hidden="true"]')];
  const tick = (text: string) => ticks.find((t) => t.textContent === text)!;
  assert.equal(tick("0").style.left, "0%");
  assert.equal(tick("3").style.left, "100%");
  assert.equal(tick("0").style.right, "");

  // ArrowRight moves forward and ArrowLeft moves back, as in an LTR page.
  await React.act(async () => {
    slider.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
  });
  await React.act(async () => {
    slider.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
  });
  assert.deepEqual(values, [2, 0]);
  await React.act(async () => root.unmount());
  container.remove();
});
