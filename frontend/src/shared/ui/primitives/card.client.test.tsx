/*
 * Mounts a Card in jsdom.
 * card.render.test.ts runs this file through jiti inside `npm run test:unit`.
 * To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { createRoot } = await import("react-dom/client");
const { Card } = await import("./card");

after(() => dom.window.close());

// An inherited style that changes on each move makes the browser compute the
// style of every element in the card again, which froze large tables.
void test("a mouse move over a Card changes no inline style", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <Card>
        <hr />
      </Card>,
    ),
  );
  const child = container.querySelector("hr")!;
  const before = container.innerHTML;
  for (const type of ["mouseover", "mousemove"]) {
    await React.act(async () => {
      child.dispatchEvent(
        new dom.window.MouseEvent(type, { bubbles: true, clientX: 40, clientY: 20 }),
      );
    });
    assert.equal(container.innerHTML, before, type);
  }
  await React.act(async () => root.unmount());
});
