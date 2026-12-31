/* The + button of the composer, with and without extra rows. composer-add-menu.render.test.ts runs it through jiti. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/new",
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
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // next-auth's channel keeps the process alive after the last test.
  BroadcastChannel: undefined,
  // The tooltip measures its trigger; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// ProseMirror measures the caret; jsdom has no layout.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[])
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
Object.assign(globalThis, { DOMRect: dom.window.DOMRect });

const { createRoot } = await import("react-dom/client");
const { Composer } = await import("./composer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { DropdownMenuItem } = await import("@/shared/ui/primitives/dropdown-menu");
const { msg } = await import("@/shared/lib/messages");

const roots: Array<() => Promise<void>> = [];
const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = async (next: React.ReactElement) => {
    await React.act(async () => root.render(next));
    await settle();
  };
  await render(node);
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return render;
}

afterEach(async () => {
  while (roots.length) await roots.pop()!();
});
after(() => dom.window.close());

const composer = (addMenuItems?: React.ReactNode) => (
  <LocaleProvider initialLocale="en">
    <Composer value="" onChange={() => {}} onSubmit={() => {}} addMenuItems={addMenuItems} />
  </LocaleProvider>
);
/** Counts the openings of the file picker. */
function picks() {
  let count = 0;
  document.querySelector<HTMLInputElement>("input[type=file]")!.click = () => void count++;
  return () => count;
}

for (const [name, items] of [
  ["no rows", undefined],
  ["only empty rows", [null, false]],
] as const)
  void test(`with ${name} the + button opens the file picker at once`, async () => {
    await mount(composer(items));
    const count = picks();
    const button = document.querySelector<HTMLElement>(
      `button[aria-label="${msg("agent.composer.attach")}"]`,
    )!;
    assert.equal(button.getAttribute("aria-haspopup"), null);
    await React.act(async () => button.click());
    assert.equal(count(), 1);
  });

void test("with rows the + button opens a menu: attach first, then the rows", async () => {
  await mount(composer([<DropdownMenuItem key="x">{"Extra"}</DropdownMenuItem>]));
  const count = picks();
  const trigger = document.querySelector<HTMLElement>(
    "button[aria-haspopup=menu]",
  )!;
  await React.act(async () =>
    trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })),
  );
  await settle();
  const rows = [...document.querySelectorAll<HTMLElement>("[role=menuitem]")];
  assert.deepEqual(
    rows.map((row) => row.textContent),
    [msg("agent.composer.attach"), "Extra"],
  );
  await React.act(async () => rows[0]!.click());
  assert.equal(count(), 1);
});
