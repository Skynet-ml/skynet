import assert from "node:assert/strict";
import path from "node:path";
import { after, afterEach, beforeEach, it, mock } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
});
after(() => dom.window.close());
const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
const { JobsStreamProvider, useJobsStream } =
  await jiti.import<typeof import("./use-jobs-stream.tsx")>("./use-jobs-stream");
const { createRoot } = await import("react-dom/client");

let visibility = "visible";
Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });

let opened = 0;
let open: ReadableStreamDefaultController<Uint8Array> | null = null;
globalThis.fetch = async (_input, init) => {
  opened += 1;
  return new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        open = controller;
        init!.signal!.addEventListener("abort", () => {
          controller.error(init!.signal!.reason);
          if (open === controller) open = null;
        });
      },
    }),
  );
};
const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
async function show(next: "visible" | "hidden") {
  visibility = next;
  await React.act(
    async () => void document.dispatchEvent(new dom.window.Event("visibilitychange")),
  );
  await settle();
}
async function pass(ms: number) {
  await React.act(async () => mock.timers.tick(ms));
  await settle();
}
async function send(event: string, data: unknown) {
  open!.enqueue(new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
  await settle();
}

let refetches = 0;
let unmount = async () => {};
beforeEach(async () => {
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  visibility = "visible";
  opened = refetches = 0;
  function List() {
    useJobsStream({ active: true, onTick: () => void (refetches += 1) });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  unmount = () => React.act(async () => root.unmount());
  await React.act(async () =>
    root.render(React.createElement(JobsStreamProvider, null, React.createElement(List))),
  );
  await settle();
  assert.equal(opened, 1);
});
afterEach(async () => {
  await unmount();
  mock.timers.reset();
});

void it("a tab hidden for less than 30 s keeps its jobs stream", async () => {
  await show("hidden");
  await pass(29_000);
  assert.ok(open);
  await show("visible");
  await pass(60_000);
  assert.ok(open, "the first wait is gone");
  assert.equal(opened, 1);
});

void it("a tab hidden for 30 s closes it, and refetches the lists on return", async () => {
  await show("hidden");
  await pass(30_000);
  assert.equal(open, null);
  await pass(3_600_000);
  assert.deepEqual([opened, refetches], [1, 0], "a hidden tab sends nothing");
  await show("visible");
  assert.equal(opened, 2);
  // Every run ended meanwhile: the lists must hear it, or they stay "running".
  await send("message", { active_jobs: [], active_count: 0 });
  assert.ok(refetches >= 1);
  await send("idle", { active_count: 0 });
  assert.ok(refetches >= 2);
});
