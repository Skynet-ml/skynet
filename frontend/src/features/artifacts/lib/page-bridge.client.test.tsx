import assert from "node:assert/strict";
import { test } from "node:test";

import { readPageAsk } from "./page-bridge";

const message = (method: string, params: unknown) => ({
  jsonrpc: "2.0",
  method: `t3/notifications/${method}`,
  params,
});
const DATA = "data:image/png;base64,aGk=";

void test("a selection needs its text and its place", () => {
  const place = { left: 1, right: 2, top: 3, bottom: 4 };
  // eslint-disable-next-line no-restricted-syntax -- a selection is page content, not interface text
  const text = "שלום";
  assert.deepEqual(readPageAsk(message("selection", { text, ...place })), {
    kind: "selection",
    text,
    ...place,
  });
  assert.equal(readPageAsk(message("selection", { text: "a", ...place, top: Infinity })), null);
  assert.equal(readPageAsk(message("selection", { text: 1, ...place })), null);
  assert.deepEqual(readPageAsk(message("selection", { text: " ", ...place, scrolled: true })), {
    kind: "no-selection",
    scrolled: true,
  });
});

void test("the list keeps the images of the page itself, and the clicked one stays in front", () => {
  const web = { src: "https://a.test/b.png", name: "web" };
  const own = { src: DATA, name: "n".repeat(300) };
  const read = readPageAsk(message("open-image", { ...own, images: [web, own], index: 1 }));
  assert.deepEqual(read, { kind: "images", images: [{ src: DATA, name: "n".repeat(200) }], index: 0 });
  assert.deepEqual(
    readPageAsk(message("open-image", { src: DATA, name: "a", images: [web], index: 0 })),
    { kind: "images", images: [{ src: DATA, name: "a" }], index: 0 },
  );
  assert.equal(readPageAsk(message("open-image", web)), null);
});

void test("a key press needs all its parts", () => {
  const press = { key: "k", code: "KeyK", metaKey: true, ctrlKey: false, shiftKey: false, altKey: false, repeat: false };
  assert.deepEqual(readPageAsk(message("keydown", press)), { kind: "key", press });
  assert.equal(readPageAsk(message("keydown", { ...press, metaKey: "yes" })), null);
  assert.equal(readPageAsk(message("other", press)), null);
  assert.equal(readPageAsk(null), null);
});
