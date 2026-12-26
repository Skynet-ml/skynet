import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";

// @ts-expect-error TS5097 -- extensionful so node --test resolves the import
import { anchorPageStepBack } from "./page-step-back.ts";

const PAGE_HEIGHT = 3000;
const SCREEN_MIDDLE = 400;

/** A page of 3000 px, scrolled down by 1000 px, drawn at `scale` around the middle of the screen. */
function openDialog(scale: number, className = "page-step-back") {
  const { window } = new JSDOM(`<main class="${className}"></main><div id="overlay"></div>`);
  Object.assign(globalThis, { window });
  window.innerHeight = SCREEN_MIDDLE * 2;
  const page = window.document.querySelector("main")!;
  Object.defineProperty(page, "offsetHeight", { value: PAGE_HEIGHT });
  page.getBoundingClientRect = () =>
    ({ top: SCREEN_MIDDLE + (-1000 - SCREEN_MIDDLE) * scale, height: PAGE_HEIGHT * scale }) as DOMRect;
  anchorPageStepBack(window.document.querySelector<HTMLElement>("#overlay"));
  return page.style.transformOrigin;
}

void test("the page steps back around the middle of the screen, not of the page", () => {
  assert.equal(openDialog(1), "50% 1400px");
});

void test("a second dialog keeps the point of the first", () => {
  const [, y] = openDialog(0.985).split(" ");
  assert.ok(Math.abs(Number.parseFloat(y!) - 1400) < 0.01, y);
});

void test("a page with no step back stays as it is", () => {
  assert.equal(openDialog(1, ""), "");
  assert.doesNotThrow(() => anchorPageStepBack(null));
});
