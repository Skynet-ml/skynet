/*
 * node --test cannot load .tsx, so byok-keys-section.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, mock, test } from "node:test";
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
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLIFrameElement: dom.window.HTMLIFrameElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  location: dom.window.location,
  history: dom.window.history,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  // A Node BroadcastChannel with a listener keeps the process alive after the tests.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = ((query: string) => ({
  matches: false,
  media: query,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
  onchange: null,
  dispatchEvent: () => false,
})) as never;
Object.assign(globalThis, { matchMedia: dom.window.matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
const appEnv = { apiUrl: "https://api.example.test", localMode: true };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = appEnv;

interface SavedKey {
  id: string;
  provider: string;
  label: string | null;
  last4: string;
  shown_length?: number;
  api_base: string | null;
  status: string;
  added_at: string;
  disabled: boolean;
  sort_order: number;
}
const savedKey = (over: Partial<SavedKey>): SavedKey => ({
  id: "key-1",
  provider: "openai",
  label: null,
  last4: "0001",
  shown_length: 32,
  api_base: null,
  status: "verified",
  added_at: "2026-01-01T00:00:00Z",
  disabled: false,
  sort_order: 0,
  ...over,
});

let stored: SavedKey[] = [];
/** The error code that the server answers for a label; other keys are saved. */
let refusals: Record<string, string> = {};
/** The server answers a new key only after this settles. */
let gate: Promise<void> = Promise.resolve();
/** The server lists the keys only after this settles. */
let keysGate: Promise<void> = Promise.resolve();
/** Answers the routing read of the keys. */
let routingAnswer = async () => json({ keys: [] });
const added: Array<Record<string, unknown>> = [];
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "https://example.test").pathname;
  if (path !== "/billing/byok/keys") {
    return path === "/account/byok-routing"
      ? routingAnswer()
      : json({ detail: "not found" }, 404);
  }
  if ((init?.method ?? "GET") === "GET") {
    await keysGate;
    return json({ keys: stored });
  }
  const body = JSON.parse(String(init!.body)) as Record<string, string | null>;
  added.push(body);
  await gate;
  const code = refusals[body.label ?? ""];
  if (code) return json({ code, detail: "refused" }, 400);
  const key = savedKey({
    id: `key-${stored.length + 1}`,
    provider: body.provider!,
    label: body.label ?? null,
    last4: (body.secret ?? "").slice(-4),
    shown_length: 0,
    api_base: body.api_base ?? null,
    sort_order: stored.length,
  });
  stored.push(key);
  return json(key, 201);
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { ToastContainer } = await import("react-toastify");
const { LocaleProvider } = await import("@/shared/providers");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { ByokKeysProvider } = await import("../providers/byok-provider");
const { ByokKeysSection } = await import("./ByokKeysSection");

after(() => dom.window.close());

/** Poll until `check` holds or the time runs out. */
async function waitFor(check: () => boolean, what: string, ms = 4000) {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) assert.fail(`timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 20));
    await React.act(async () => {});
  }
}

/** Move the clock of the progress lines by 2 s, and let them see it. */
async function skipTwoSeconds() {
  const realNow = performance.now.bind(performance);
  mock.method(performance, "now", () => realNow() + 2000);
  await React.act(() => new Promise((done) => setTimeout(done, 600)));
}

/** Render the key section with the given saved keys, in the desktop app or the hosted app. */
async function renderKeys(keys: SavedKey[], localMode = true, shown = keys.length) {
  appEnv.localMode = localMode;
  stored = [...keys];
  refusals = {};
  added.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider
        session={{ user: { name: "Test User", email: "t@example.test" }, expires: "2099-01-01" }}
        refetchOnWindowFocus={false}
      >
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <ByokKeysProvider>
              <ByokKeysSection />
              <ToastContainer />
            </ByokKeysProvider>
          </TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  await waitFor(
    () => container.querySelectorAll("li[data-key-id]").length === shown,
    "the saved keys",
  );
  return {
    container,
    card: (id: string) => container.querySelector(`li[data-key-id="${id}"]`)!,
    async cleanup() {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const button = (root: Element, name: string) =>
  [...root.querySelectorAll("button")].find(
    (b) => b.getAttribute("aria-label") === name || b.textContent === name,
  );
const click = (el: HTMLElement | undefined) => {
  assert.ok(el, "the button exists");
  return React.act(async () => el.click());
};

/** Type into a controlled field the way React sees it. */
async function type(field: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto =
    field.tagName === "TEXTAREA"
      ? dom.window.HTMLTextAreaElement.prototype
      : dom.window.HTMLInputElement.prototype;
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

const importBox = (root: Element) =>
  root.querySelector<HTMLTextAreaElement>(
    `textarea[aria-label="${msg("settings.keys.json_title")}"]`,
  )!;

/** Open the JSON import, enter the entries and check them. */
async function enterJson(root: Element, entries: unknown[]) {
  await click(button(root, msg("settings.keys.json_advanced")));
  await type(importBox(root), JSON.stringify(entries));
  await click(button(root, msg("settings.keys.json_validate")));
}

const BASE = "http://192.168.1.20:8000/v1";

void test("the import names the entry that failed and keeps only that entry", async () => {
  const view = await renderKeys([]);
  try {
    refusals = { "Lab server": "billing.byok_key_rejected" };
    const entries = [
      { provider: "openai", api_key: "test-first-0001", label: "First" },
      { provider: "custom", api_key: "test-lab-0002", api_base: BASE, label: "Lab server" },
      { provider: "custom", api_key: "", api_base: "http://localhost:11434/v1", label: "Ollama" },
    ];
    await enterJson(view.container, entries);
    await click(button(view.container, formatMsg("settings.keys.json_import_count", { count: 3 })));
    const reason = formatMsg("settings.keys.json_err_rejected", { provider: "Lab server" });
    await waitFor(() => view.container.textContent!.includes(reason), "the failed entry");

    assert.deepEqual(
      added.map((body) => [body.label, body.secret]),
      entries.map((entry) => [entry.label, entry.api_key]),
    );
    assert.deepEqual(JSON.parse(importBox(view.container).value), [entries[1]]);
    assert.equal(view.container.querySelectorAll("li[data-key-id]").length, 2);
  } finally {
    await view.cleanup();
  }
});

void test("a refused address is named, and a new edit clears the error", async () => {
  const view = await renderKeys([]);
  try {
    refusals = { Lab: "billing.byok_invalid_endpoint" };
    const entries = [{ provider: "custom", api_key: "test-lab-0002", api_base: BASE, label: "Lab" }];
    await enterJson(view.container, entries);
    await click(button(view.container, formatMsg("settings.keys.json_import_count", { count: 1 })));
    const reason = formatMsg("settings.keys.json_err_endpoint_local", { base: BASE });
    await waitFor(() => view.container.textContent!.includes(reason), "the refused address");
    assert.deepEqual(JSON.parse(importBox(view.container).value), entries, "the text stays");

    await type(importBox(view.container), JSON.stringify(entries, null, 1));
    assert.equal(view.container.textContent!.includes(reason), false);
  } finally {
    await view.cleanup();
  }
});

void test("the import needs a key in the hosted app, and only custom may omit it locally", async () => {
  const custom = { provider: "custom", api_key: "", api_base: "https://llm.example/v1", label: "Mine" };
  const missing = formatMsg("settings.keys.json_err_missing", { field: "api_key" });
  const importOne = formatMsg("settings.keys.json_import_count", { count: 1 });
  for (const [localMode, entry, refused] of [
    [false, custom, true],
    [true, custom, false],
    [true, { provider: "openai", api_key: "", label: "Mine" }, true],
  ] as const) {
    const view = await renderKeys([], localMode);
    try {
      await enterJson(view.container, [entry]);
      assert.equal(view.container.textContent!.includes(missing), refused);
      assert.equal(button(view.container, importOne) === undefined, refused);
      if (refused) assert.ok(view.container.textContent!.includes("Mine"), "names the entry");
    } finally {
      await view.cleanup();
    }
  }
});

void test("the text and its tools are locked while an import runs", async () => {
  const view = await renderKeys([]);
  let open = () => {};
  gate = new Promise((resolve) => (open = resolve));
  try {
    refusals = { Lab: "billing.byok_key_rejected" };
    await enterJson(view.container, [
      { provider: "openai", api_key: "test-first-0001", label: "First" },
      { provider: "custom", api_key: "test-lab-0002", api_base: BASE, label: "Lab" },
    ]);
    const locked = () => [
      importBox(view.container).readOnly,
      ...(["json_use_example", "json_format", "json_validate"] as const).map(
        (key) => button(view.container, msg(`settings.keys.${key}`))!.disabled,
      ),
    ];
    assert.deepEqual(locked(), [false, false, false, false]);
    await click(button(view.container, formatMsg("settings.keys.json_import_count", { count: 2 })));
    await waitFor(() => added.length === 1, "the first request");
    assert.deepEqual(locked(), [true, true, true, true]);
    open();
    await waitFor(() => !importBox(view.container).readOnly, "the end of the import");
    assert.deepEqual(locked(), [false, false, false, false]);
  } finally {
    open();
    gate = Promise.resolve();
    await view.cleanup();
  }
});

void test("a key that is not text and a misspelled field are errors in both apps", async () => {
  const custom = { provider: "custom", api_base: "https://llm.example/v1", label: "Mine" };
  const wrongType = formatMsg("settings.keys.json_err_type", { field: "api_key" });
  const missing = formatMsg("settings.keys.json_err_missing", { field: "api_key" });
  const importOne = formatMsg("settings.keys.json_import_count", { count: 1 });
  for (const localMode of [true, false]) {
    for (const [extra, reason] of [
      [{ api_key: 12345 }, wrongType],
      [{ api_key: null }, wrongType],
      [{ apikey: "test-lab-0002" }, formatMsg("settings.keys.json_err_unknown", { field: "apikey" })],
    ] as const) {
      const view = await renderKeys([], localMode);
      try {
        await enterJson(view.container, [{ ...custom, ...extra }]);
        const shown = view.container.textContent!;
        assert.ok(shown.includes(reason), reason);
        if (reason === wrongType) assert.equal(shown.includes(missing), false, "one reason only");
        assert.equal(button(view.container, importOne), undefined);
      } finally {
        await view.cleanup();
      }
    }
  }
});

void test("each optional field of the wrong type is an error in both apps", async () => {
  const good = { provider: "openai", api_key: "test-first-0001" };
  const text = (field: string) => formatMsg("settings.keys.json_err_type", { field });
  const object = formatMsg("settings.keys.json_err_object", { field: "params" });
  const importOne = formatMsg("settings.keys.json_import_count", { count: 1 });
  for (const localMode of [true, false]) {
    for (const [extra, reason] of [
      [{ api_base: ["https://proxy.example/v1"] }, text("api_base")],
      [{ provider: "custom", api_base: 5 }, text("api_base")],
      [{ label: 5 }, text("label")],
      [{ params: "temperature=1" }, object],
      [{ params: [1] }, object],
    ] as const) {
      const view = await renderKeys([], localMode);
      try {
        await enterJson(view.container, [{ ...good, ...extra }]);
        const shown = view.container.textContent!;
        assert.ok(shown.includes(reason), reason);
        assert.equal(
          shown.includes(msg("settings.keys.json_err_custom_base")),
          false,
          "one reason only",
        );
        assert.equal(button(view.container, importOne), undefined);
      } finally {
        await view.cleanup();
      }
    }
  }
});

void test("an entry without a provider and a label is named by its number", async () => {
  const good = { provider: "openai", api_key: "test-first-0001", label: "First" };
  for (const bad of [{}, 5, []]) {
    const view = await renderKeys([]);
    try {
      await enterJson(view.container, [good, bad]);
      assert.ok(
        view.container.textContent!.includes(formatMsg("settings.keys.json_entry", { n: 2 })),
        JSON.stringify(bad),
      );
      assert.equal(
        view.container.textContent!.includes(msg("settings.keys.json_err_not_object")),
        bad === 5 || Array.isArray(bad),
        JSON.stringify(bad),
      );
    } finally {
      await view.cleanup();
    }
  }
});

void test("the older import forms still work", async () => {
  const importOne = formatMsg("settings.keys.json_import_count", { count: 1 });
  const all =
    '{"provider": "custom", "api_key": "test-lab-0002", "api_base": "https://llm.example/v1", "label": "Mine", "params": {"a": 1}}';
  for (const text of [
    all,
    `[${all}]`,
    '[{"provider": "openai", // required\n "api_key": "test-first-0001"}]',
    '{"provider": "openai", "api_key": "test-first-0001", "api_base": null, "label": null, "params": null}',
  ]) {
    const view = await renderKeys([], false);
    try {
      await click(button(view.container, msg("settings.keys.json_advanced")));
      await type(importBox(view.container), text);
      await click(button(view.container, msg("settings.keys.json_validate")));
      assert.ok(button(view.container, importOne), text);
    } finally {
      await view.cleanup();
    }
  }
});

void test("the import preview shows only the end of a key", async () => {
  const view = await renderKeys([]);
  try {
    await enterJson(view.container, [
      { provider: "openai", api_key: "test-preview-secret-9876" },
      { provider: "openai", api_key: "abcd" },
    ]);
    // The text box and its help text hold these words too, so read only the table.
    const shown = view.container.querySelector(".overflow-x-auto")!.textContent!;
    assert.ok(shown.includes("9876"));
    assert.equal(shown.includes("secret"), false);
    assert.equal(shown.includes("abcd"), false, "a short key shows no text");
  } finally {
    await view.cleanup();
  }
});

void test("a saved key shows dots for its rounded length, and a server without a key says so", async () => {
  const view = await renderKeys([
    savedKey({ id: "long" }),
    savedKey({ id: "short", shown_length: 16, sort_order: 1 }),
    savedKey({ id: "old", shown_length: undefined, sort_order: 2 }),
    savedKey({
      id: "none",
      provider: "custom",
      last4: "",
      shown_length: 0,
      api_base: BASE,
      sort_order: 3,
    }),
  ]);
  try {
    const dots = (id: string) => view.card(id).textContent!.match(/•+/)?.[0].length ?? 0;
    assert.deepEqual(["long", "short", "old", "none"].map(dots), [28, 12, 28, 0]);
    assert.ok(view.card("long").textContent!.includes("0001"));
    assert.ok(view.card("none").textContent!.includes(msg("settings.keys.no_key")));
    assert.ok(view.card("none").textContent!.includes(BASE));
    assert.equal(view.card("long").textContent!.includes(msg("settings.keys.no_key")), false);
  } finally {
    await view.cleanup();
  }
});

void test("the hosted app offers no custom provider but still lists a saved one", async () => {
  const name = msg("settings.keys.custom_provider");
  const custom = savedKey({ provider: "custom", api_base: "https://llm.example/v1" });
  for (const [keys, localMode, offered] of [
    [[], false, false],
    [[custom], false, true],
    [[], true, true],
  ] as Array<[SavedKey[], boolean, boolean]>) {
    const view = await renderKeys(keys, localMode);
    try {
      assert.equal(view.container.textContent!.includes(name), offered);
    } finally {
      await view.cleanup();
    }
  }
});

void test("the desktop form saves a custom server without a key", async () => {
  const view = await renderKeys([]);
  try {
    const add = [...view.container.querySelectorAll("button")].filter(
      (b) => b.getAttribute("aria-label") === msg("settings.keys.add"),
    );
    await click(add.at(-1));
    const form = view.container.querySelector("form")!;
    assert.equal(form.getAttribute("aria-label"), msg("settings.keys.custom_add_title"));
    const save = () => button(form, msg("settings.keys.save"))!;
    assert.equal(save().disabled, true, "an address is needed");
    await type(form.querySelector<HTMLInputElement>('input[type="url"]')!, BASE);
    assert.equal(save().disabled, false);
    await click(save());
    await waitFor(() => view.container.querySelector("li[data-key-id]") !== null, "the new key");
    assert.deepEqual([added[0]!.provider, added[0]!.secret, added[0]!.api_base], ["custom", "", BASE]);
  } finally {
    await view.cleanup();
  }
});

void test("a key card keeps the place of its routing until the routing loads or fails", async () => {
  const before = routingAnswer;
  let fail = () => {};
  routingAnswer = () =>
    new Promise((resolve) => (fail = () => resolve(json({ detail: "down" }, 500))));
  const view = await renderKeys([savedKey({})]);
  try {
    const bone = () => view.card("key-1").querySelector(".h-7.w-20");
    const line = () => view.container.querySelector("[role=progressbar]");
    assert.ok(bone(), "a bone while the routing loads");
    assert.ok(!line());
    await skipTwoSeconds();
    assert.ok(line(), "a long routing read shows its progress");
    await React.act(async () => fail());
    await waitFor(() => bone() === null, "the bone to go");
    assert.ok(!line());
    assert.equal(expectedWait("byok-routing"), null, "a failed read teaches no time");
  } finally {
    mock.restoreAll();
    routingAnswer = before;
    await view.cleanup();
  }
});

void test("a long first read of the keys shows its progress until the keys come", async () => {
  let open = () => {};
  keysGate = new Promise((resolve) => (open = resolve));
  const view = await renderKeys([savedKey({})], true, 0);
  const line = () => view.container.querySelector("[role=progressbar]");
  try {
    assert.ok(!line());
    await skipTwoSeconds();
    assert.ok(line());
    await React.act(async () => open());
    await waitFor(() => view.card("key-1") !== null, "the saved key");
    assert.ok(!line(), "no progress next to the keys");
  } finally {
    mock.restoreAll();
    open();
    keysGate = Promise.resolve();
    await view.cleanup();
  }
});
