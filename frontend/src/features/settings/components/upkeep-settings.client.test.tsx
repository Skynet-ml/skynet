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
/** The switches as the backend holds them. */
const enabled: Record<string, boolean> = { "storage-cleanup": false, "chat-restart": true, "keep-awake": true };
/** A switch that the backend cannot save now. */
let refused = "";
/** A switch that the backend cannot read now. */
let unread = "";
let sizes: Record<string, number | null> | null = null;
function respond(call: string, body: unknown): [number, unknown] {
  // Without the engine only the switches of Skynet show; engine-settings.client.test.tsx covers the rest.
  if (call === "GET /local/engine/status") return [200, { state: "off" }];
  if (call === "GET /local/upkeep/storage") return sizes ? [200, sizes] : [500, {}];
  const name = call.split("/")[3]!;
  if (call.endsWith("/run"))
    return [200, { worktrees: ["/w/one"], kept: [{ path: "/w/two", reason: "dirty" }] }];
  if (call.startsWith("GET") && name === unread) return [500, {}];
  if (call.startsWith("PUT") && name === refused) return [502, {}];
  if (call.startsWith("PUT")) enabled[name] = (body as { enabled: boolean }).enabled;
  return [200, { enabled: enabled[name] }];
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
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { UpkeepSettings } = await import("./UpkeepSettings");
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

const switches = () =>
  [...document.querySelectorAll<HTMLElement>('[role="switch"]')].map((node) =>
    node.getAttribute("aria-checked"),
  );
const changes = () => requests.filter(({ call }) => !call.startsWith("GET"));

void test("the cleanup is off until the user turns it on", () =>
  mounted(<UpkeepSettings />, async () => {
    assert.deepEqual(switches(), ["true", "true", "false"]);
    assert.deepEqual(changes(), []);
    await React.act(async () =>
      document.querySelectorAll<HTMLElement>('[role="switch"]')[2]!.click(),
    );
    await settle();
    assert.deepEqual(changes(), [
      { call: "PUT /local/upkeep/storage-cleanup", body: { enabled: true } },
    ]);
    assert.deepEqual(switches(), ["true", "true", "true"]);
  }));

void test("a switch that cannot be read hides only its own row", async () => {
  unread = "keep-awake";
  try {
    await mounted(<UpkeepSettings />, async () => {
      assert.equal(switches().length, 2);
      assert.ok(!document.body.textContent!.includes(msg("keep_awake.label")));
      assert.ok(button(msg("settings.upkeep.run.button")));
    });
  } finally {
    unread = "";
  }
});

void test("the computer stays awake until the user turns it off, and a failed save keeps the old choice", () =>
  mounted(<UpkeepSettings />, async () => {
    const awake = () =>
      [...document.querySelectorAll<HTMLElement>('[role="switch"]')].find(
        (node) =>
          document.getElementById(node.getAttribute("aria-labelledby")!)?.textContent ===
          msg("keep_awake.label"),
      )!;
    const toggle = async () => {
      await React.act(async () => awake().click());
      await settle();
    };
    assert.equal(awake().getAttribute("aria-checked"), "true");
    await toggle();
    assert.deepEqual(changes(), [
      { call: "PUT /local/upkeep/keep-awake", body: { enabled: false } },
    ]);
    assert.equal(awake().getAttribute("aria-checked"), "false");
    refused = "keep-awake";
    await toggle();
    refused = "";
    assert.equal(awake().getAttribute("aria-checked"), "false");
  }));

void test("a cleanup by hand runs only after the confirmation, and names what stays", () =>
  mounted(<UpkeepSettings />, async () => {
    await click("Clean up");
    assert.deepEqual(changes(), []);
    await click("Clean up");
    assert.deepEqual(
      changes().map(({ call }) => call),
      ["POST /local/upkeep/storage-cleanup/run"],
    );
    assert.match(text(), /Worktrees removed: 1/);
    assert.match(text(), /\/w\/two: It stays because it has changes\./);
  }));

/** The size in the row of a part; null when the part has no row. */
const sizeOf = (part: string) => {
  const label = msg(`settings.upkeep.size.${part}` as Parameters<typeof msg>[0]);
  const title = [...document.querySelectorAll("section span")].find(
    (node) => node.textContent === label,
  );
  const row = title?.closest(".border-b");
  return row ? row.lastElementChild!.textContent!.replace(/[\u2066-\u2069]/g, "") : null;
};

void test("each part shows its size, an unknown part has no row, and a cleanup reads the sizes again", async () => {
  const first = {
    worktrees: 3 * 1024 ** 3,
    engine_files: 0,
    engine_database: 20 * 1024 ** 2,
    engine_database_free: 5 * 1024 ** 2,
    app_files: 1536,
    app_database: null,
  };
  sizes = first;
  try {
    await mounted(<UpkeepSettings />, async () => {
      assert.equal(sizeOf("worktrees"), "3 GB");
      assert.equal(sizeOf("engine_database"), "20 MB");
      assert.equal(sizeOf("engine_files"), "0 B");
      assert.equal(sizeOf("app_files"), "1.5 KB");
      assert.equal(sizeOf("app_database"), null);
      assert.deepEqual(changes(), []);
      sizes = { ...first, worktrees: 1024 ** 3 };
      await click("Clean up");
      await click("Clean up");
      assert.equal(sizeOf("worktrees"), "1 GB");
    });
  } finally {
    sizes = null;
  }
});

void test("the switches stay when the sizes cannot be read", () =>
  mounted(<UpkeepSettings />, async () => {
    assert.equal(switches().length, 3);
    assert.equal(sizeOf("worktrees"), null);
  }));
