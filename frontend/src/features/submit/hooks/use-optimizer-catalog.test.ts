import assert from "node:assert/strict";
import path from "node:path";
import { after, afterEach, beforeEach, it, mock } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

import type { ApiSource } from "@/shared/lib/api-route";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
const env = { apiUrl: "https://desktop.test", localMode: true };
Object.assign(dom.window, { __APP_ENV__: env });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
after(() => dom.window.close());
let visibility = "visible";
Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
const { useOptimizerCatalog } =
  await jiti.import<typeof import("./use-optimizer-catalog.ts")>("./use-optimizer-catalog");
const { createRoot } = await import("react-dom/client");

let available = false;
let requests = 0;
let answer: (() => void) | null = null;
globalThis.fetch = async (input) => {
  if (!String(input).includes("/optimizers")) return Response.json({});
  requests += 1;
  const options = ["auto", "gepa", "autoresearch", "shinka_evolve"].map((id) => ({
    id,
    available,
  }));
  await new Promise<void>((resolve) => (answer = resolve));
  return Response.json({ data_mode: "pairs", options });
};

const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
async function reply() {
  answer!();
  await settle();
}
async function come(target: EventTarget, event: string) {
  await React.act(async () => void target.dispatchEvent(new dom.window.Event(event)));
  await settle();
}

let seen: ReturnType<typeof useOptimizerCatalog>;
let unmount = async () => {};
async function open(source: ApiSource) {
  function Screen() {
    seen = useOptimizerCatalog("pairs", source);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  unmount = () => React.act(async () => root.unmount());
  await React.act(async () => root.render(React.createElement(Screen)));
  await settle();
  await reply();
  assert.equal(requests, 1);
}
const usable = () => seen.optimizerCatalog?.options.filter((o) => o.available).map((o) => o.id);

beforeEach(() => {
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  visibility = "visible";
  available = false;
  env.localMode = true;
  requests = 0;
});
afterEach(async () => {
  await unmount();
  mock.timers.reset();
});

for (const [name, target, event] of [
  ["the window gets focus", window, "focus"],
  ["the page becomes visible", document, "visibilitychange"],
] as const) {
  void it(`unavailable optimizers are read again when ${name}`, async () => {
    await open("local");
    assert.deepEqual(usable(), []);

    available = true;
    await come(target, event);
    assert.equal(requests, 2);
    // The old options stay on the screen until the answer comes.
    assert.deepEqual(usable(), []);
    await reply();
    assert.deepEqual(usable(), ["auto", "gepa", "autoresearch", "shinka_evolve"]);

    await come(window, "focus");
    await come(document, "visibilitychange");
    assert.equal(requests, 2);
  });
}

void it("one return to the window sends one request, and the next return sends another", async () => {
  await open("local");
  await React.act(async () => {
    document.dispatchEvent(new dom.window.Event("visibilitychange"));
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  await come(window, "focus");
  assert.equal(requests, 2);

  await reply();
  await come(window, "focus");
  assert.equal(requests, 3);
});

void it("nothing is read in a hidden page or on a timer", async () => {
  await open("local");
  await React.act(async () => mock.timers.tick(600_000));
  await settle();
  visibility = "hidden";
  await come(document, "visibilitychange");
  assert.equal(requests, 1);
});

void it("a closed screen reads nothing", async () => {
  await open("local");
  await unmount();
  await come(window, "focus");
  assert.equal(requests, 1);
});

for (const [name, source, localMode] of [
  ["the web choice of the desktop app", "hosted", true],
  ["the web app", "local", false],
] as const) {
  void it(`${name} reads the catalog once`, async () => {
    env.localMode = localMode;
    await open(source);
    await come(window, "focus");
    assert.equal(requests, 1);
  });
}
