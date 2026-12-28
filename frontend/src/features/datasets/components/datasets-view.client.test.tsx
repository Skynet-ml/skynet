/*
 * The search bar of the datasets page keeps its height on a narrow screen.
 * datasets-view.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/datasets",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  customElements: dom.window.customElements,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  // An open channel would keep the test process alive.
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
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (() => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
})) as never;
globalThis.matchMedia = dom.window.matchMedia;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { SessionProvider } = await import("@/shared/providers/session-provider");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { SettingsModalProvider } = await import("@/features/settings");
const { DatasetsView } = await import("./DatasetsView");
const { DatasetPickerDialog } = await import("./DatasetPickerDialog");
const { DatasetPreviewPanel } = await import("./DatasetPreviewPanel");
const { DatasetRowsView } = await import("./DatasetRowsView");
const { DatasetUsageButton } = await import("./DatasetUsageButton");
const { layoutHint, rememberLayout } = await import("@/shared/lib/layout-hint");
const { msg } = await import("@/shared/lib/messages");
const { expectedWait } = await import("@/shared/lib/wait-estimate");

const session = {
  user: { email: "user@example.test", name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: "token",
};
const dataset = {
  id: "a",
  name: "First",
  role: "owner",
  row_count: 1,
  column_count: 1,
  byte_size: 10,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};
// A test sets these to hold the answer of a request.
let library: () => Promise<Response> = async () => Response.json({ datasets: [dataset] });
let saves = 0;
let save: () => Promise<Response> = async () => Response.json(dataset);
globalThis.fetch = async (input, init) => {
  const url = String(input);
  if (init?.method === "POST" && url.includes("/datasets/library")) {
    saves += 1;
    return save();
  }
  if (url.includes("/api/auth/session")) return Response.json(session);
  if (url.includes("/datasets/library")) return library();
  return Response.json({});
};
after(() => dom.window.close());

const settle = () =>
  React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))));

async function mountView() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider session={session as never}>
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <AppRouterContext.Provider value={{ push() {}, replace() {} } as never}>
              <SearchParamsContext.Provider value={new URLSearchParams() as never}>
                <SettingsModalProvider>
                  <DatasetsView />
                </SettingsModalProvider>
              </SearchParamsContext.Provider>
            </AppRouterContext.Provider>
          </TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  return { container, root };
}

void test("the search bar grows only in the row layout, so the column layout keeps its height", async () => {
  const { container, root } = await mountView();
  await settle();

  const bar = container.querySelector("[data-search-bar]");
  const row = bar?.parentElement;
  // Before the checks: a mounted view keeps the process alive after a failure.
  await React.act(async () => root.unmount());
  assert.ok(bar, "the search bar shows");
  assert.ok(row?.classList.contains("flex-col"));
  // In a column, flex-1 sets the height to 0 and lets the bar shrink.
  assert.equal(bar.classList.contains("flex-1"), false);
  assert.equal(bar.classList.contains("shrink-0"), true);
  assert.equal(bar.classList.contains("sm:flex-1"), true);
});

void test("a slow first load and a slow upload each show one progress line", async (t) => {
  let now = 0;
  t.mock.method(performance, "now", () => now);
  t.mock.timers.enable({ apis: ["setInterval"] });
  const pass = (ms: number) =>
    React.act(async () => {
      now += ms;
      t.mock.timers.tick(ms);
    });
  const progress = () => container.querySelectorAll('[role="progressbar"]').length;
  let answerLibrary: (response: Response) => void = () => {};
  library = () => new Promise((resolve) => (answerLibrary = resolve));
  let answerSave: (response: Response) => void = () => {};
  save = () => new Promise((resolve) => (answerSave = resolve));

  const { container, root } = await mountView();
  try {
    await settle();
    await pass(1500);
    assert.equal(container.querySelectorAll('[aria-busy="true"]').length > 0, true);
    assert.equal(progress(), 1);
    await React.act(async () => answerLibrary(Response.json({ datasets: [dataset] })));
    await settle();
    assert.equal(progress(), 0);
    assert.ok(container.textContent?.includes("First"));

    const input = container.querySelector<HTMLInputElement>('input[type="file"]');
    assert.ok(input);
    // The File of Node: the one of jsdom has no text().
    const file = new File(["a,b\n1,2\n"], "rows.csv", { type: "text/csv" });
    Object.defineProperty(input, "files", { configurable: true, value: [file] });
    const pick = () =>
      React.act(async () => {
        input.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      });
    await pick();
    await settle();
    await pass(1500);
    assert.equal(saves, 1);
    assert.equal(progress(), 1);
    assert.ok(container.textContent?.includes("First"), "the list stays during the upload");
    await pick();
    await settle();
    assert.equal(saves, 1, "a second upload waits for the first");
    await React.act(async () => answerSave(Response.json(dataset)));
    await settle();
    assert.equal(progress(), 0);
  } finally {
    await React.act(async () => root.unmount());
  }
});

void test("a picker closed before its list lands teaches no time and shows no empty library", async (t) => {
  let now = 0;
  t.mock.method(performance, "now", () => now);
  library = () => new Promise(() => {});
  const learned = expectedWait("datasets");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (open: boolean) =>
    React.act(async () =>
      root.render(
        <SessionProvider session={session as never}>
          <LocaleProvider initialLocale="en">
            <TooltipProvider>
              <DatasetPickerDialog open={open} onOpenChange={() => {}} onPick={() => {}} />
            </TooltipProvider>
          </LocaleProvider>
        </SessionProvider>,
      ),
    );
  // jsdom has no animations: name one for each state, so the dialog stays to fade out.
  const computed = globalThis.getComputedStyle;
  t.mock.method(globalThis, "getComputedStyle", (el: HTMLElement) => {
    const style = computed(el);
    return new Proxy(style, {
      get(target, key) {
        if (key === "animationName") return el.dataset.state === "closed" ? "fade-out" : "fade-in";
        const value: unknown = Reflect.get(target, key, target);
        return typeof value === "function" ? value.bind(target) : value;
      },
    });
  });
  try {
    await render(true);
    assert.ok(document.querySelector('[role="dialog"] [aria-busy="true"]'));
    now += 5000;
    await render(false);
    await settle();
    assert.equal(expectedWait("datasets"), learned);
    const closing = document.querySelector('[role="dialog"][data-state="closed"]');
    assert.ok(closing, "the dialog still fades out");
    assert.equal(closing.textContent?.includes(msg("submit.dataset.library_empty")), false);
  } finally {
    await React.act(async () => root.unmount());
  }
});

void test("the loading rows take this dataset's own counts, not the ones of the last dataset", async () => {
  rememberLayout("dataset-rows:columns", 6);
  rememberLayout("dataset-rows:rows", 7);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (bones?: { columns: number; rows: number }) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <DatasetRowsView
              rows={null}
              bones={bones}
              readerIndex={null}
              setReaderIndex={() => {}}
            />
          </TooltipProvider>
        </LocaleProvider>,
      ),
    );
  const size = () => [
    container.querySelectorAll("thead th").length,
    container.querySelectorAll("tbody tr").length,
  ];
  try {
    await show();
    const [lastColumns, lastRows] = size();
    await show({ columns: 2, rows: 3 });
    const [columns, rows] = size();
    assert.equal(lastColumns! - columns!, 4);
    assert.deepEqual([lastRows, rows], [7, 3]);
    // An empty dataset opens on its message, with no table around it.
    await show({ columns: 2, rows: 0 });
    assert.equal(container.querySelector("table"), null);
    assert.ok(container.textContent!.includes(msg("datasets.detail.rows_empty")));
  } finally {
    await React.act(async () => root.unmount());
  }
});

void test("only an import preview sets the size of the next loading table", async () => {
  const size = () => ["columns", "rows"].map((part) => layoutHint(`dataset-rows:${part}`));
  rememberLayout("dataset-rows:columns", 6);
  rememberLayout("dataset-rows:rows", 7);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (table: React.ReactNode) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <TooltipProvider>{table}</TooltipProvider>
        </LocaleProvider>,
      ),
    );
  const rows = { columns: ["a", "b"], rows: [{ a: "1", b: "2" }] };
  try {
    await show(<DatasetRowsView rows={rows} readerIndex={null} setReaderIndex={() => {}} />);
    assert.ok(container.querySelector("tbody tr"));
    assert.deepEqual(size(), [6, 7]);
    await show(<DatasetPreviewPanel rows={rows} />);
    assert.deepEqual(size(), [2, 1]);
  } finally {
    await React.act(async () => root.unmount());
  }
});

void test("a slow list of a dataset's runs shows a progress line and teaches no time", async (t) => {
  let now = 0;
  t.mock.method(performance, "now", () => now);
  t.mock.timers.enable({ apis: ["setInterval"] });
  const learned = expectedWait("dataset-usage");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (optimizations: [] | null) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <DatasetUsageButton optimizations={optimizations} />
        </LocaleProvider>,
      ),
    );
  const progress = () => document.querySelectorAll('[role="progressbar"]').length;
  try {
    await show(null);
    await React.act(async () => container.querySelector("button")!.click());
    assert.equal(progress(), 0);
    await React.act(async () => {
      now += 1500;
      t.mock.timers.tick(1500);
    });
    assert.equal(progress(), 1);
    await show([]);
    assert.equal(progress(), 0);
    assert.equal(expectedWait("dataset-usage"), learned);
  } finally {
    await React.act(async () => root.unmount());
  }
});
