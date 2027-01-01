/*
 * Mounts the import menu and its two dialogs in jsdom, with every answer held back by hand.
 * connectors-tab.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test } from "node:test";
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
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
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
  ShadowRoot: dom.window.ShadowRoot,
  // The spotlight mask animates an SVG cut-out.
  SVGElement: dom.window.SVGElement,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
Object.assign(dom.window, { __APP_MESSAGES__: buildActiveCatalog("en") });

// Each request waits here until the test answers it.
let requests: Array<{ path: string; answer: (body: unknown, status?: number) => Promise<void> }> =
  [];
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = new URL(String(input), "https://api.example.test");
  return new Promise<Response>((resolve) => {
    requests.push({
      path: url.pathname + url.search,
      answer: async (body, status = 200) => {
        await act(async () => {
          resolve(
            new Response(JSON.stringify(body), {
              status,
              headers: { "Content-Type": "application/json" },
            }),
          );
          await new Promise((done) => setTimeout(done, 0));
        });
      },
    });
  });
}) as typeof fetch;

/** Take the oldest open request whose path contains `part`, after the search delay. */
async function request(part: string) {
  for (let tries = 0; tries < 50; tries++) {
    const index = requests.findIndex((r) => r.path.includes(part));
    if (index >= 0) return requests.splice(index, 1)[0]!;
    await act(() => new Promise((done) => setTimeout(done, 20)));
  }
  throw new Error(`no request ${part}; open: ${requests.map((r) => r.path).join(", ")}`);
}

const { act } = React;
const { createRoot } = await import("react-dom/client");
const { SettingsModalProvider } = await import("@/features/settings");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ConnectorImportDialog } = await import("./ConnectorImportDialog");
const { HuggingFaceImportDialog } = await import("./HuggingFaceImportDialog");
const { ImportFromMenu } = await import("./ImportFromMenu");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { layoutHint, rememberLayout, resetLayoutHintsForTests } = await import(
  "@/shared/lib/layout-hint"
);

after(() => dom.window.close());

let now = 0;
let unmount = async () => {};

async function pass(ms: number) {
  now += ms;
  await act(async () => mock.timers.tick(ms));
}

beforeEach(() => {
  now = 0;
  requests = [];
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
});

afterEach(async () => {
  await unmount();
  mock.timers.reset();
  mock.restoreAll();
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
});

async function mount(node: React.ReactNode) {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  await act(async () =>
    root.render(
      <SettingsModalProvider>
        <TooltipProvider>{node}</TooltipProvider>
      </SettingsModalProvider>,
    ),
  );
}

const text = () => document.body.textContent ?? "";
const progress = () => document.querySelector("[role=progressbar]");
const button = (label: string | RegExp) => {
  const el = [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
    typeof label === "string" ? b.textContent?.trim() === label : label.test(b.textContent ?? ""),
  );
  assert.ok(el, `no button ${label}`);
  return el;
};
const click = (el: HTMLElement) => act(async () => el.click());

async function search(value: string) {
  const input = document.querySelector<HTMLInputElement>("[role=dialog] input")!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
      input,
      value,
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

const hubDataset = (id: string) => ({
  id,
  author: null,
  downloads: 1,
  likes: 0,
  private: false,
  gated: false,
  last_modified: null,
});
const file = (name: string) => ({ ref: name, name, kind: "file", size: 2048, modified: null });
const PREVIEW = {
  columns: [{ name: "question", type: "string" }],
  rows: [{ question: "Why?" }],
  num_rows_total: 1,
};

void test("Hugging Face: the first search shows bones, a new search dims the old rows", async () => {
  await mount(<HuggingFaceImportDialog open onOpenChange={() => {}} />);
  assert.ok(document.querySelector("[role=dialog] [role=status]"), "bones show");
  assert.ok(!progress());
  await pass(6000);
  assert.equal(document.querySelectorAll("[role=progressbar]").length, 1);
  await (await request("/datasets?")).answer({ datasets: [hubDataset("acme/first")] });
  assert.ok(!progress());
  const list = document.querySelector("[role=dialog] ul")!;
  assert.equal(list.getAttribute("aria-busy"), "false");

  await search("second");
  assert.match(list.textContent ?? "", /first/);
  assert.equal(list.getAttribute("aria-busy"), "true");
  assert.match(list.className, /opacity-60/);
  await (await request("/datasets?")).answer({ datasets: [hubDataset("acme/second")] });
  assert.match(list.textContent ?? "", /second/);
  assert.doesNotMatch(list.className, /opacity-60/);
});

void test("Hugging Face: the footer stays through the split and preview reads, one progress line runs", async () => {
  await mount(<HuggingFaceImportDialog open onOpenChange={() => {}} />);
  await (await request("/datasets?")).answer({ datasets: [hubDataset("acme/first")] });
  await click(button(/first/));
  assert.ok(button("Import").disabled, "nothing to import yet");
  await pass(5500);
  const splits = await request("/splits");
  await splits.answer({
    splits: [{ config: "default", split: "train", num_rows: 1, num_bytes: 1_000_000 }],
  });
  assert.equal(document.querySelectorAll("[role=progressbar]").length, 1, "still the same wait");
  assert.ok(!button("Import").disabled);
  await pass(500);
  await (await request("/preview")).answer(PREVIEW);
  assert.ok(!progress());
  assert.equal(expectedWait("hf:preview"), 6000);

  await click(button("Import"));
  await pass(6000);
  assert.ok(progress());
  await (await request("/import")).answer({ detail: "no" }, 500);
  assert.ok(!progress());
  assert.equal(expectedWait("hf:import", 1_000_000), null, "a failed import teaches nothing");
});

void test("a connector never shows an empty list before its first listing, and dims a new search", async () => {
  await mount(<ConnectorImportDialog provider="notion" open onOpenChange={() => {}} />);
  await pass(3000);
  await (
    await request("/connectors")
  ).answer({
    connectors: [{ provider: "notion", connected: true }],
  });
  assert.ok(document.querySelector("[role=dialog] [role=status]"), "bones show");
  await pass(3000);
  assert.equal(document.querySelectorAll("[role=progressbar]").length, 1);
  await (await request("/browse")).answer({ entries: [file("old.csv")], location_url: null });
  assert.equal(expectedWait("connector:browse:notion"), 6000, "the link check is in the wait");

  await search("new");
  const list = document.querySelector("[role=dialog] ul")!;
  assert.match(list.textContent ?? "", /old\.csv/);
  assert.equal(list.getAttribute("aria-busy"), "true");
  await (await request("/browse")).answer({ entries: [file("new.csv")], location_url: null });
  assert.match(list.textContent ?? "", /new\.csv/);
  assert.equal(list.getAttribute("aria-busy"), "false");
});

void test("a connector import shows its progress, and a finished one becomes the estimate", async () => {
  await mount(<ConnectorImportDialog provider="notion" open onOpenChange={() => {}} />);
  await (
    await request("/connectors")
  ).answer({
    connectors: [{ provider: "notion", connected: true }],
  });
  await (await request("/browse")).answer({ entries: [file("data.csv")], location_url: null });
  await click(button(/data\.csv/));
  await (await request("/preview")).answer(PREVIEW);
  await click(button("Import"));
  await pass(6000);
  assert.equal(progress()?.getAttribute("aria-label"), "Importing…");
  await (await request("/import")).answer({ dataset: { id: "d1" }, deduplicated: false });
  assert.ok(!progress());
  assert.equal(expectedWait("connector:import:notion", 2048), 6000);
});

/** Hold a dialog open or closed from the test, as the import menu does. */
function holder(dialog: (open: boolean, onOpenChange: (open: boolean) => void) => React.ReactNode) {
  const state = { open: true, set: (_open: boolean) => {} };
  function Holder() {
    const [open, setOpen] = React.useState(true);
    state.open = open;
    state.set = setOpen;
    return dialog(open, setOpen);
  }
  return { state, node: <Holder /> };
}

const dialogs = {
  "Hugging Face": {
    render: (open: boolean, onOpenChange: (open: boolean) => void) => (
      <HuggingFaceImportDialog open={open} onOpenChange={onOpenChange} />
    ),
    async pick() {
      await (await request("/datasets?")).answer({ datasets: [hubDataset("acme/first")] });
      await click(button(/first/));
      await (
        await request("/splits")
      ).answer({
        splits: [{ config: "default", split: "train", num_rows: 1, num_bytes: 1 }],
      });
      await (await request("/preview")).answer(PREVIEW);
    },
  },
  connector: {
    render: (open: boolean, onOpenChange: (open: boolean) => void) => (
      <ConnectorImportDialog provider="notion" open={open} onOpenChange={onOpenChange} />
    ),
    async pick() {
      await (
        await request("/connectors")
      ).answer({
        connectors: [{ provider: "notion", connected: true }],
      });
      await (await request("/browse")).answer({ entries: [file("data.csv")], location_url: null });
      await click(button(/data\.csv/));
      await (await request("/preview")).answer(PREVIEW);
    },
  },
};

for (const [name, dialog] of Object.entries(dialogs)) {
  for (const status of [200, 500]) {
    void test(`${name}: an old import that ends with ${status} leaves the reopened dialog alone`, async () => {
      const { state, node } = holder(dialog.render);
      await mount(node);
      await dialog.pick();
      await click(button("Import"));
      const old = await request("/import");
      await act(async () => state.set(false));
      await act(async () => state.set(true));
      await dialog.pick();
      await click(button("Import"));
      const current = await request("/import");

      await old.answer({ dataset: { id: "old" }, deduplicated: false }, status);
      assert.ok(state.open, "the new dialog stays open");
      assert.ok(button("Importing…").disabled, "the new import still runs");
      assert.ok(!document.querySelector("[role=dialog] [role=alert]"), "no error of the old one");

      await current.answer({ dataset: { id: "new" }, deduplicated: false });
      assert.ok(!state.open, "its own import closes it");
    });
  }
}

async function openMenu() {
  await mount(<ImportFromMenu onImported={() => {}} />);
  const trigger = document.querySelector<HTMLButtonElement>("button")!;
  await act(async () => {
    trigger.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  return document.querySelector("[role=menu]")!;
}

/** Answer every read of the menu: once for its first show and once for the open itself. */
async function answerMenu() {
  while (requests.length > 0) {
    const next = requests.shift()!;
    await next.answer(
      next.path.startsWith("/connectors")
        ? { connectors: [{ provider: "notion", connected: true }] }
        : { connections: [] },
    );
  }
}

void test("the import menu keeps a place for the linked providers while they load", async () => {
  rememberLayout("import-menu", ["huggingface", "notion"]);
  const menu = await openMenu();
  assert.equal(menu.querySelectorAll("[role=separator]").length, 2, "the group keeps its line");
  assert.equal(menu.querySelectorAll("[aria-hidden=true] .react-loading-skeleton").length, 3);
  assert.match(menu.textContent ?? "", /Hugging Face/);
  assert.ok(menu.querySelector("[role=status]"), "a bone shows");
  await pass(6000);
  assert.equal(menu.querySelectorAll("[role=progressbar]").length, 1);
  assert.ok(!menu.querySelector("[role=status] [role=progressbar]"));
  await answerMenu();
  assert.match(menu.textContent ?? "", /Notion/);
  assert.equal(menu.querySelectorAll("[role=separator]").length, 2, "nothing moves");
  assert.ok(!menu.querySelector("[role=status]"));
  assert.ok(!text().includes("undefined"));
});

void test("the import menu shows bones when nothing says which providers come", async () => {
  // An older version of the app kept a number here.
  rememberLayout("import-menu", 2);
  const menu = await openMenu();
  assert.ok(menu.querySelector("[role=status]"));
  assert.equal(menu.querySelectorAll(".react-loading-skeleton").length, 5, "a heading and two rows");
  await answerMenu();
  assert.ok(!menu.querySelector("[role=status]"));
  assert.match(menu.textContent ?? "", /Notion/);
});

void test("Hugging Face: a new search starts the clock again, and only its own time counts", async () => {
  await mount(<HuggingFaceImportDialog open onOpenChange={() => {}} />);
  await request("/datasets?");
  await pass(5000);
  assert.ok(progress());
  await search("second");
  assert.ok(!progress(), "the new search did not wait yet");
  const second = await request("/datasets?");
  await pass(1500);
  await second.answer({ datasets: [hubDataset("acme/second")] });
  assert.equal(expectedWait("hf:search"), 1500);
});

void test("a connector search starts the clock again, and only its own time counts", async () => {
  await mount(<ConnectorImportDialog provider="notion" open onOpenChange={() => {}} />);
  await (
    await request("/connectors")
  ).answer({ connectors: [{ provider: "notion", connected: true }] });
  await request("/browse");
  await pass(5000);
  await search("new");
  const second = await request("/browse");
  await pass(1500);
  await second.answer({ entries: [file("new.csv")], location_url: null });
  assert.equal(expectedWait("connector:browse:notion"), 1500);
});

void test("a folder that a hover started to load counts from the hover", async () => {
  let date = 1_000_000;
  mock.method(Date, "now", () => date);
  await mount(<ConnectorImportDialog provider="notion" open onOpenChange={() => {}} />);
  await (
    await request("/connectors")
  ).answer({ connectors: [{ provider: "notion", connected: true }] });
  await (
    await request("/browse")
  ).answer({
    entries: [{ ref: "f1", name: "Reports", kind: "folder", size: null, modified: null }],
    location_url: null,
  });
  const folder = button(/Reports/);
  await act(async () => {
    folder.dispatchEvent(new dom.window.MouseEvent("mouseover", { bubbles: true }));
    folder.dispatchEvent(new dom.window.FocusEvent("focusin", { bubbles: true }));
  });
  const read = await request("/browse");
  date += 3000;
  await pass(3000);
  await click(folder);
  await pass(1000);
  date += 1000;
  await read.answer({ entries: [file("in.csv")], location_url: null });
  assert.equal(expectedWait("connector:browse:notion"), 4000);
});

void test("an import of an unknown size does not change the time of sized imports", async () => {
  await mount(<HuggingFaceImportDialog open onOpenChange={() => {}} />);
  await (await request("/datasets?")).answer({ datasets: [hubDataset("acme/first")] });
  await click(button(/first/));
  await (
    await request("/splits")
  ).answer({ splits: [{ config: "default", split: "train", num_rows: null, num_bytes: null }] });
  await (await request("/preview")).answer(PREVIEW);
  await click(button("Import"));
  await pass(6000);
  await (await request("/import")).answer({ dataset: { id: "d1" }, deduplicated: false });
  assert.equal(expectedWait("hf:import:unsized"), 6000);
  assert.equal(expectedWait("hf:import", 1000), null);
  await unmount();
  requests = [];

  await mount(<ConnectorImportDialog provider="notion" open onOpenChange={() => {}} />);
  await (
    await request("/connectors")
  ).answer({ connectors: [{ provider: "notion", connected: true }] });
  await (
    await request("/browse")
  ).answer({ entries: [{ ...file("data.csv"), size: null }], location_url: null });
  await click(button(/data\.csv/));
  await (await request("/preview")).answer(PREVIEW);
  await click(button("Import"));
  await pass(7000);
  await (await request("/import")).answer({ dataset: { id: "d1" }, deduplicated: false });
  assert.equal(expectedWait("connector:import:notion:unsized"), 7000);
  assert.equal(expectedWait("connector:import:notion", 1000), null);
});

void test("an import keeps the size it started with when the user goes back to the list", async () => {
  const { node } = holder(dialogs.connector.render);
  await mount(node);
  await dialogs.connector.pick();
  await click(button("Import"));
  const running = await request("/import");
  await pass(6000);
  await click(document.querySelector<HTMLElement>('[role=dialog] button[aria-label="Back"]')!);
  await running.answer({ dataset: { id: "d1" }, deduplicated: false });
  assert.equal(expectedWait("connector:import:notion", 2048), 6000);
  assert.equal(expectedWait("connector:import:notion:unsized"), null);
});

void test("Hugging Face: another split has its own time, and a dataset with no splits teaches none", async () => {
  await mount(<HuggingFaceImportDialog open onOpenChange={() => {}} />);
  await (
    await request("/datasets?")
  ).answer({ datasets: [hubDataset("acme/empty"), hubDataset("acme/first")] });
  await click(button(/empty/));
  await pass(5000);
  await (await request("/splits")).answer({ splits: [] });
  assert.equal(expectedWait("hf:preview"), null);

  await click(
    document.querySelector<HTMLElement>('[role=dialog] button[aria-label="Back to search"]')!,
  );
  await click(button(/first/));
  await pass(1500);
  const split = (name: string) => ({ config: "default", split: name, num_rows: 1, num_bytes: 1 });
  await (await request("/splits")).answer({ splits: [split("train"), split("test")] });
  await pass(1500);
  await (await request("/preview")).answer(PREVIEW);
  assert.equal(expectedWait("hf:preview"), 3000);

  const press = (el: Element, key: string) =>
    act(async () => {
      el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
    });
  await press(document.querySelector("[role=combobox]")!, "ArrowDown");
  const option = [...document.querySelectorAll("[role=option]")].find((el) =>
    /test/.test(el.textContent ?? ""),
  )!;
  await press(option, "Enter");
  const preview = await request("/preview");
  await pass(1200);
  await preview.answer(PREVIEW);
  assert.equal(expectedWait("hf:preview:split"), 1200);
  assert.equal(expectedWait("hf:preview"), 3000);
});

void test("Hugging Face: only the list without a search sets the bones of the next visit", async () => {
  await mount(<HuggingFaceImportDialog open onOpenChange={() => {}} />);
  await (
    await request("/datasets?")
  ).answer({ datasets: [hubDataset("acme/first"), hubDataset("acme/second")] });
  assert.equal(layoutHint("hf-search"), 2);
  await search("first");
  await (await request("/datasets?")).answer({ datasets: [hubDataset("acme/first")] });
  assert.equal(layoutHint("hf-search"), 2);
});

void test("a connector: only the root list without a search sets the bones of the next visit", async () => {
  rememberLayout("connector-browse:gdrive", 5);
  await mount(<ConnectorImportDialog provider="notion" open onOpenChange={() => {}} />);
  await (
    await request("/connectors")
  ).answer({ connectors: [{ provider: "notion", connected: true }] });
  await (
    await request("/browse")
  ).answer({ entries: [file("a.csv"), file("b.csv")], location_url: null });
  assert.equal(layoutHint("connector-browse:notion"), 2);
  await search("a");
  await (await request("/browse")).answer({ entries: [file("a.csv")], location_url: null });
  assert.equal(layoutHint("connector-browse:notion"), 2);
  assert.equal(layoutHint("connector-browse:gdrive"), 5, "another connector keeps its own count");
});
