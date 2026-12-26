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
  Element: dom.window.Element,
  Node: dom.window.Node,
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
  localMode: false,
};

type Row = { id: string; name: string; role: string; updated_at: string };
const dataset = (id: string, name: string): Row => ({
  id,
  name,
  role: "owner",
  updated_at: "2026-11-01T10:00:00Z",
});
// Each request waits here until the test answers it.
const lists: Array<(rows: Row[]) => Promise<void>> = [];
const renames: Array<(body: unknown, status?: number) => Promise<void>> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input));
  if (!pathname.startsWith("/datasets/library")) throw new Error(`unexpected request ${pathname}`);
  return new Promise<Response>((done) => {
    const reply = (body: unknown, status = 200) =>
      React.act(async () => {
        done(Response.json(body, { status }));
        await new Promise((next) => setTimeout(next, 0));
      });
    if (init?.method === "PATCH") renames.push(reply);
    else lists.push((rows) => reply({ datasets: rows }));
  });
}) as typeof fetch;
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { useDatasets } = await import("../hooks/use-datasets");
const { DatasetRenameDialog } = await import("./DatasetRenameDialog");
after(() => dom.window.close());

let refetch = () => {};
let setOpen: (open: boolean) => void = () => {};
function Page() {
  const library = useDatasets();
  const [open, set] = React.useState(false);
  refetch = library.refetch;
  setOpen = set;
  const first = library.datasets[0];
  return (
    <>
      <output>{library.datasets.map((row) => row.name).join(",")}</output>
      {first && <DatasetRenameDialog dataset={first as never} open={open} onOpenChange={set} />}
    </>
  );
}

void test("a rename closes the dialog and shows at once, and late answers do not undo it", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const names = () => container.querySelector("output")!.textContent;
  const field = () =>
    document.querySelector<HTMLInputElement>(`input[aria-label="${msg("datasets.rename.label")}"]`);
  const rename = async (name: string) => {
    await React.act(async () => setOpen(true));
    const input = field()!;
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, name);
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    const save = [...document.querySelectorAll<HTMLButtonElement>("button")].find(
      (node) => node.textContent === msg("datasets.rename.save"),
    )!;
    await React.act(async () => save.click());
  };
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <Page />
        </LocaleProvider>,
      ),
    );
    await lists[0]!([dataset("d1", "Old"), dataset("d2", "Other")]);

    await rename("New");
    assert.equal(names(), "New,Other");
    assert.equal(field(), null, "the dialog is closed");
    await renames[0]!({ detail: "down" }, 500);
    assert.equal(names(), "Old,Other", "a failure takes back only this name");
    await React.act(async () => setOpen(true));
    assert.equal(field()!.value, "New", "the typed name is still there");
    await React.act(async () => setOpen(false));

    // The list read starts before the save and answers after it.
    await React.act(async () => refetch());
    await rename("Newer");
    await renames[1]!(dataset("d1", "Newer"));
    await lists[1]!([dataset("d1", "Old"), dataset("d2", "Other")]);
    assert.equal(names(), "Newer,Other");
    // A read from after the save shows the server's name, also one from another tab.
    await React.act(async () => refetch());
    await lists[2]!([dataset("d1", "Newest"), dataset("d2", "Other")]);
    assert.equal(names(), "Newest,Other");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
