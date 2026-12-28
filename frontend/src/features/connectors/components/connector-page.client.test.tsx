/*
 * Mounts the connector page, the directory cards and the logo band in jsdom.
 * connectors-tab.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { McpDirectoryEntry } from "@/shared/lib/api";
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

const { createRoot } = await import("react-dom/client");
const { ConnectorPage } = await import("./ConnectorPage");
const { ConnectorDirectory } = await import("./ConnectorDirectory");
const { LogoMarquee } = await import("@/shared/ui/logo-marquee");
const { act } = React;

after(() => dom.window.close());

let unmount = async () => {};
afterEach(() => unmount());

const flush = () => act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));

async function mount(node: React.ReactNode) {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  const render = async (next: React.ReactNode) => {
    await act(async () => root.render(next));
    await flush();
  };
  await render(node);
  return { host, render };
}

const click = async (el: HTMLElement | null | undefined) => {
  assert.ok(el);
  await act(async () => el.click());
  await flush();
};
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (el) => (el.getAttribute("aria-label") ?? el.textContent) === label,
  );

const page = (over: Partial<React.ComponentProps<typeof ConnectorPage>> = {}) => (
  <ConnectorPage
    open
    logo={null}
    name="Notion"
    detail="mcp.notion.com"
    wait={null}
    status="Not connected"
    category="Knowledge"
    onClose={() => {}}
    onClosed={() => {}}
    {...over}
  />
);

void test("the page names the connector and shows its state and category", async () => {
  await mount(page());
  const dialog = document.querySelector("[role=dialog]")!;
  const text = (attribute: string) =>
    document.getElementById(dialog.getAttribute(attribute) ?? "")?.textContent;
  assert.equal(text("aria-labelledby"), "Notion");
  assert.equal(text("aria-describedby"), "mcp.notion.com");
  assert.match(dialog.textContent!, /Not connected.*Knowledge/);
  assert.equal(
    dialog.querySelectorAll("button").length,
    1,
    "no action while its state is not known",
  );
});

void test("the page runs its action, but not while it is busy", async () => {
  let runs = 0;
  const run = () => void runs++;
  const { render } = await mount(page({ action: { label: "Connect", run } }));
  await click(button("Connect"));
  assert.equal(runs, 1);
  await render(page({ action: { label: "Connect", busy: true, run } }));
  const busy = [...document.querySelectorAll("button")].find((el) => el.disabled);
  assert.equal(busy?.getAttribute("aria-busy"), "true");
  await click(busy);
  assert.equal(runs, 1);
});

void test("Back closes the page, and the owner then places the focus", async () => {
  const events: string[] = [];
  const props = { onClose: () => events.push("close"), onClosed: () => events.push("closed") };
  const { render } = await mount(page(props));
  await click(button("Back"));
  assert.deepEqual(events, ["close"]);
  await render(page({ ...props, open: false }));
  assert.deepEqual(events, ["close", "closed"]);
});

const PRESET = {
  name: "notion",
  title: "Notion",
  url: "https://mcp.notion.com/mcp",
  category: "knowledge",
} as unknown as McpDirectoryEntry;

const directory = (over: Partial<React.ComponentProps<typeof ConnectorDirectory>> = {}) => (
  <ConnectorDirectory
    presets={[PRESET]}
    keyProviders={[]}
    starting={null}
    spotlight={null}
    onOpen={() => {}}
    onConnect={() => {}}
    onAddKey={() => {}}
    {...over}
  />
);

void test("a directory card opens the page, and its own button connects", async () => {
  const events: string[] = [];
  const { host } = await mount(
    directory({
      onConnect: (preset) => events.push(`connect ${preset.name}`),
      onOpen: (id, from) => events.push(`open ${id} from ${from.tagName}`),
    }),
  );
  await click(host.querySelector<HTMLElement>("li button"));
  await click(button("Connect Notion"));
  assert.deepEqual(events, ["open notion from BUTTON", "connect notion"]);
});

const LOGOS = ["a", "b", "c", "d", "e"].map((id) => ({ id, name: id.toUpperCase(), logo: null }));

void test("the logo band is decoration until it can open an item", async () => {
  const { host, render } = await mount(<LogoMarquee items={LOGOS} />);
  assert.equal(host.querySelectorAll("button").length, 0);
  assert.equal(host.firstElementChild?.getAttribute("aria-hidden"), "true");
  const opened: Array<[string, HTMLElement]> = [];
  await render(<LogoMarquee items={LOGOS} onOpen={(item, from) => opened.push([item.id, from])} />);
  assert.equal(host.firstElementChild?.getAttribute("aria-hidden"), null);
  const all = [...host.querySelectorAll<HTMLElement>("button")];
  const visible = all.filter((el) => !el.hasAttribute("aria-hidden"));
  assert.deepEqual(visible.map((el) => el.textContent).sort(), ["A", "B", "C", "D", "E"]);
  assert.ok(all.every((el) => el.tabIndex === -1));
  // A click on a repeated button gives the focus back to the one that screen readers know.
  await click(all.findLast((el) => el.dataset.marqueeItem === "c"));
  assert.equal(opened[0]![0], "c");
  assert.equal(
    opened[0]![1],
    visible.find((el) => el.dataset.marqueeItem === "c"),
  );
});

void test("the logo band moves the same way while it loads and after", async () => {
  // 28 logos give each row seven, so a row holds as many buttons as the loading band.
  const items = Array.from({ length: 28 }, (_, i) => ({ id: `${i}`, name: `${i}`, logo: null }));
  const { host, render } = await mount(<LogoMarquee items={[]} />);
  const motion = () =>
    [...host.querySelectorAll<HTMLElement>("div")]
      .filter((el) => el.className.includes("animate-[logo-marquee"))
      .map((row) => ({
        className: row.className,
        duration: row.style.animationDuration,
        direction: row.style.animationDirection,
      }));
  const loading = motion();
  assert.equal(host.querySelectorAll("button").length, 0);
  assert.equal(loading.length, 4);
  assert.ok(loading.every((row) => parseFloat(row.duration) > 0));
  await render(<LogoMarquee items={items} />);
  assert.match(host.textContent!, /27/);
  assert.deepEqual(motion(), loading);
});

void test("the page shows the wait for its state, and no wait after the state is here", async () => {
  const wait = { elapsedMs: 4000, fraction: null, secondsLeft: null, late: false };
  const { render } = await mount(page({ status: null, wait }));
  const lines = () => document.querySelectorAll("[role=dialog] [role=progressbar]").length;
  assert.equal(lines(), 1);
  await render(page({ wait }));
  assert.equal(lines(), 0);
});
