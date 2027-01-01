import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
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
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

const calls: Array<{ call: string; args: unknown[] }> = [];
let state = "on";
/** The answers of the engine's methods; a method without an answer fails. */
let engine: Record<string, (...args: never[]) => unknown> = {};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.replace(/^\/local\/engine\/(v1\/)?/, "");
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (path === "status") return json({ state });
  const { args } = JSON.parse(String(init!.body)) as { args: never[] };
  calls.push({ call: path, args });
  const answer = engine[path];
  return answer ? json({ result: answer(...args) }) : json({ code: "failed", message: "no" }, 502);
}) as typeof fetch;
const changes = () => calls.filter(({ args }) => args.length > 0 && typeof args[0] === "object");
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { toast } = await import("react-toastify");
const { LoadNotice } = await import("@/features/keep-awake");
const { OwnPrices } = await import("./OwnPrices");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].findLast(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};

const text = () => document.body.textContent!;
type Key = Parameters<typeof msg>[0];

/** Mount a node with a new engine answer book, run `body`, and unmount it. */
async function mounted(node: React.ReactNode, body: () => Promise<void>) {
  calls.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(<LocaleProvider initialLocale="en">{node}</LocaleProvider>),
    );
    await settle();
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

/** Type in the field with this label. */
async function type(label: Key, value: string) {
  const name = [...document.querySelectorAll("label")].find((node) => node.textContent === msg(label));
  assert.ok(name, `a field "${label}"`);
  const field = document.getElementById(name.htmlFor) as HTMLInputElement;
  const set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await React.act(async () => {
    set.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}
const PRICE = { input: 3, output: 15, cacheRead: null, cacheWrite: null };

void test("an own price is added, becomes another model's name, and goes away", async () => {
  let held: { prices: Array<{ model: string }>; names: Array<{ model: string; countAs: string }> } = {
    prices: [],
    names: [],
  };
  engine = {
    "usage/prices": () => held,
    "usage/setPrice": ({ model, price }: { model: string; price: object | null }) =>
      (held = { ...held, prices: price ? [{ model, ...price }] : [] }),
    "usage/setName": ({ model, countAs }: { model: string; countAs: string | null }) =>
      (held = { ...held, names: countAs ? [{ model, countAs }] : [] }),
  };
  let reads = 0;
  await mounted(<OwnPrices onChanged={() => reads++} />, async () => {
    await click(msg("project_actions.edit"));
    await type("localUsage.prices.model", "my-model");
    await type("localUsage.prices.input", "abc");
    await type("localUsage.prices.output", "15");
    assert.equal(button(msg("localUsage.prices.add"))!.disabled, true);
    assert.ok(text().includes(msg("localUsage.prices.invalid")));
    await type("localUsage.prices.input", "3");
    await click(msg("localUsage.prices.add"));
    assert.deepEqual(changes(), [
      { call: "usage/setPrice", args: [{ model: "my-model", price: PRICE }] },
    ]);
    assert.equal(reads, 1);

    await click("Edit my-model");
    await click(msg("localUsage.prices.kind.name"));
    await type("localUsage.prices.countAs", "big-model");
    await click(msg("project_actions.save"));
    // The new rule is safe before the old one goes away.
    assert.deepEqual(changes().slice(1), [
      { call: "usage/setName", args: [{ model: "my-model", countAs: "big-model" }] },
      { call: "usage/setPrice", args: [{ model: "my-model", price: null }] },
    ]);

    await click("Delete my-model");
    await click(msg("project_actions.delete"));
    assert.deepEqual(changes().at(-1), {
      call: "usage/setName",
      args: [{ model: "my-model", countAs: null }],
    });
    assert.deepEqual(held, { prices: [], names: [] });
    assert.equal(reads, 3);
  });
});

void test("a refused price keeps the form, and a failed read offers one more try", async () => {
  engine = { "usage/prices": () => ({ prices: [], names: [] }) };
  await mounted(<OwnPrices onChanged={() => assert.fail("nothing changed")} />, async () => {
    await click(msg("project_actions.edit"));
    await type("localUsage.prices.model", "my-model");
    await type("localUsage.prices.input", "3");
    await type("localUsage.prices.output", "15");
    await click(msg("localUsage.prices.add"));
    assert.ok([...document.querySelectorAll("input")].some((node) => node.value === "my-model"));
  });
  engine = {};
  await mounted(<OwnPrices onChanged={() => undefined} />, async () =>
    assert.ok(button(msg("settings.retry"))),
  );
});

void test("the engine off hides the own prices", async () => {
  state = "off";
  await mounted(<OwnPrices onChanged={() => undefined} />, async () => assert.equal(text(), ""));
  state = "on";
});

void test("the engine hears that this window is open, and again when it goes to the back", async () => {
  const seen: Array<Record<string, unknown>> = [];
  engine = {
    "keepAwake/lastFreeze": () => null,
    "keepAwake/seen": (now: Record<string, unknown>) => (seen.push(now), null),
  };
  await mounted(<LoadNotice />, async () => {
    await settle();
    assert.equal(seen.length, 1);
    assert.equal(seen[0]!.active, true);
    window.dispatchEvent(new window.Event("blur"));
    await settle();
    assert.equal(seen.length, 2);
    assert.equal(seen[1]!.window, seen[0]!.window);
  });
  window.dispatchEvent(new window.Event("blur"));
  await settle();
  assert.equal(seen.length, 2);
});

void test("a stop of the engine is told once, and an old one is not", async (t) => {
  const told: unknown[] = [];
  t.mock.method(toast, "warn", (words: unknown) => void told.push(words));
  const freeze = (at: number) => ({
    "keepAwake/lastFreeze": () => ({
      at: new Date(at).toISOString(),
      seconds: 12,
      load: null,
      cores: 8,
    }),
  });
  engine = freeze(Date.now() - 60_000);
  await mounted(<LoadNotice />, async () => assert.deepEqual(told, []));
  engine = freeze(Date.now() + 60_000);
  await mounted(<LoadNotice />, async () => {
    await settle();
    assert.equal(told.length, 1);
  });
});

void test("the delete of a rule keeps the text of another one", async () => {
  engine = {
    "usage/prices": () => ({ prices: [{ model: "old-model", ...PRICE }], names: [] }),
    "usage/setPrice": () => ({ prices: [], names: [] }),
  };
  await mounted(<OwnPrices onChanged={() => undefined} />, async () => {
    await click(msg("project_actions.edit"));
    await type("localUsage.prices.model", "new-model");
    await click("Delete old-model");
    await click(msg("project_actions.delete"));
    assert.equal(text().includes("old-model"), false);
    assert.ok([...document.querySelectorAll("input")].some((node) => node.value === "new-model"));
  });
});
