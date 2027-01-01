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

const requests: Array<{ call: string; body: unknown }> = [];
let failing = "";
function respond(_call: string, body: unknown): [number, unknown] {
  const { value } = body as { value: string };
  return value === failing ? [500, { detail: "down" }] : [200, { file: `/private/${value.length}` }];
}
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const call = `${init?.method ?? "GET"} ${new URL(String(input)).pathname}`;
  const body: unknown = init?.body ? JSON.parse(String(init.body)) : null;
  requests.push({ call, body });
  const [status, answer] = respond(call, body);
  return new Response(JSON.stringify(answer), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { PAIRED_ENV } = await import("@/shared/lib/__fixtures__/paired-fetch");
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { PastedSecrets } = await import("./pasted-secrets");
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

/** Mount a node, run `body`, and unmount it. */
async function mounted(node: React.ReactNode, body: () => Promise<void>) {
  requests.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(<LocaleProvider initialLocale="en">{node}</LocaleProvider>),
    );
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

const one = { name: "ONE", value: "first-key-1234", text: "ONE=first-key-1234" };
const two = { name: "TWO", value: "second-key-56789", text: "second-key-56789" };
let inserted: string[] = [];
function Draft({ first }: { first: Array<typeof one> }) {
  const [secrets, setSecrets] = React.useState(first);
  return (
    <PastedSecrets
      secrets={secrets}
      onChange={setSecrets}
      onInsert={(added) => inserted.push(added)}
    />
  );
}

void test("a saved key puts its file in the draft, never its value", () => {
  inserted = [];
  return mounted(<Draft first={[one, two]} />, async () => {
    assert.ok(!text().includes(one.value));
    await click("Secure all keys");
    assert.deepEqual(
      requests.map(({ call }) => call),
      ["POST /local/pasted-secrets", "POST /local/pasted-secrets"],
    );
    assert.equal(inserted.length, 2);
    assert.match(inserted[0]!, /^ONE .*\/private\/14/);
    assert.ok(!inserted.join().includes("key-"));
    assert.ok(!button("ONE") && !button("TWO"));
  });
});

void test("a key that could not be saved stays as a chip", () => {
  inserted = [];
  failing = two.value;
  return mounted(<Draft first={[one, two]} />, async () => {
    await click("Secure all keys");
    assert.equal(inserted.length, 1);
    assert.ok(!button("ONE") && button("TWO"));
    failing = "";
  });
});

void test("the value shows on request, and goes in as text only after a confirmation", () => {
  inserted = [];
  return mounted(<Draft first={[one]} />, async () => {
    await click("ONE");
    assert.ok(!text().includes(one.value));
    await click("Show the key");
    assert.ok(text().includes(one.value));
    await click("Paste as is");
    assert.deepEqual(inserted, []);
    await click("Paste as is");
    assert.deepEqual(inserted, [one.text]);
    assert.deepEqual(requests, []);
  });
});

void test("a paired browser cannot save a key on the computer, and can still paste it", () => {
  inserted = [];
  const env = dom.window as unknown as { __APP_ENV__: object };
  const before = env.__APP_ENV__;
  env.__APP_ENV__ = PAIRED_ENV;
  return mounted(<Draft first={[one]} />, async () => {
    assert.ok(button("ONE"));
    assert.equal(button("Secure the key"), undefined);
    await click("ONE");
    await click("Paste as is");
    await click("Paste as is");
    assert.deepEqual(inserted, [one.text]);
    assert.deepEqual(requests, []);
  }).finally(() => {
    env.__APP_ENV__ = before;
  });
});
