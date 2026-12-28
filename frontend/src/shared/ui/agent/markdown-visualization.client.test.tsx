/*
 * Mounts a chart fence in jsdom and checks the progress of its load.
 * markdown-visualization.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { after, test, type TestContext } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
after(() => dom.window.close());

// The chart runtime is a bundler text import that jiti cannot load, so an
// empty stand-in fills jiti's module cache before the renderer asks for it.
const RUNTIME = new URL("./visualization-runtime.ts", import.meta.url).pathname;
createRequire(import.meta.url).cache[RUNTIME] = {
  id: RUNTIME,
  filename: RUNTIME,
  loaded: true,
  exports: { VISUALIZATION_RUNTIME: [] },
} as never;

const { createRoot } = await import("react-dom/client");
const { default: MarkdownVisualization } = await import("./markdown-visualization");
const { USERCONTENT_HELLO } = await import("./usercontent");

const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

/** A clock that the test moves, for the progress of a long wait. */
function clock(t: TestContext) {
  let now = 0;
  t.mock.timers.enable({ apis: ["setInterval"] });
  t.mock.method(performance, "now", () => now);
  return (ms: number) =>
    React.act(async () => {
      now += ms;
      t.mock.timers.tick(ms);
    });
}

/** Act as the chart's host page: say hello, take the call, and answer it. */
async function answer(reply: { type: "ready" } | { type: "error"; message: string }) {
  const frame = document.querySelector("iframe")!;
  const target = frame.contentWindow!;
  let port: MessagePort | undefined;
  target.postMessage = ((_: unknown, __: string, ports: MessagePort[]) => {
    port = ports[0];
  }) as typeof target.postMessage;
  const hello = Object.assign(new dom.window.Event("message"), {
    source: target,
    origin: new URL(frame.src).origin,
    data: { type: USERCONTENT_HELLO },
  });
  await React.act(async () => window.dispatchEvent(hello));
  assert.ok(port, "the app hands the page its channel");
  const { id } = await new Promise<{ id: string }>((resolve) => {
    port!.onmessage = (event) => resolve(event.data as { id: string });
  });
  port.postMessage({ ...reply, id });
  await flush();
  port.close();
}

void test("a slow chart shows its time, and only a chart that draws teaches the next", async (t) => {
  const pass = clock(t);
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  const show = async (code: string) => {
    await React.act(async () => root.render(<MarkdownVisualization key={code} code={code} />));
    await flush();
  };
  const text = () => container.textContent ?? "";
  await show("<p>one</p>");
  await pass(8000);
  assert.match(text(), /0:08/);
  await answer({ type: "error", message: "broken" });
  assert.ok(container.querySelector('[role="alert"]'));
  await show("<p>two</p>");
  await pass(10_000);
  assert.match(text(), /0:10/, "the broken chart gives no estimate");
  await answer({ type: "ready" });
  assert.doesNotMatch(text(), /0:/);
  await show("<p>three</p>");
  await pass(5000);
  assert.match(text(), /about 5 sec left/);
  await React.act(async () => root.unmount());
  container.remove();
});
