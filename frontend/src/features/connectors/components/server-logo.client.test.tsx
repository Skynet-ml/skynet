/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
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
  CustomEvent: dom.window.CustomEvent,
  HTMLInputElement: dom.window.HTMLInputElement,
  DocumentFragment: dom.window.DocumentFragment,
  NodeFilter: dom.window.NodeFilter,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  customElements: dom.window.customElements,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
const matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
Object.assign(dom.window, { matchMedia });
Object.assign(globalThis, { matchMedia });
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = buildActiveCatalog("en");

const PNG = "data:image/png;base64,iVBORw0KGgo=";
const SVG = `data:image/svg+xml;base64,${btoa('<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>')}`;

// Each request waits in `asked` until the test answers it.
const asked: Array<{
  path: string;
  answer: (icon: string | null, status?: number) => Promise<void>;
}> = [];
globalThis.fetch = ((input: RequestInfo | URL) => {
  const url = new URL(String(input), "https://api.example.test");
  return new Promise<Response>((resolve) => {
    asked.push({
      path: url.pathname + url.search,
      answer: async (icon, status = 200) => {
        await React.act(async () => {
          resolve(
            new Response(JSON.stringify({ icon }), {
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

const { createRoot } = await import("react-dom/client");
const { ServerLogo } = await import("./ServerLogo");

after(() => dom.window.close());

let unmounts: Array<() => void> = [];
beforeEach(() => {
  testWindow.__APP_ENV__ = { localMode: true };
});
afterEach(async () => {
  for (const unmount of unmounts) unmount();
  // The limiter is shared, so no request may stay open for the next test.
  while (asked.length) await asked.shift()!.answer(null);
  unmounts = [];
});

async function mount(...logos: React.ReactElement[]) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (nodes: React.ReactElement[]) =>
    React.act(async () => {
      root.render(nodes.map((node, index) => <span key={index}>{node}</span>));
    });
  await render(logos);
  let mounted = true;
  const unmount = () => {
    if (mounted) React.act(() => root.unmount());
    mounted = false;
  };
  unmounts.push(unmount);
  return {
    container,
    unmount,
    render: (...nodes: React.ReactElement[]) => render(nodes),
    image: () => container.querySelector("img")?.getAttribute("src") ?? null,
    mcpLogos: () => container.querySelectorAll('span[aria-hidden="true"] > svg').length,
  };
}

void test("a row stays empty until the logo of a server on this Mac arrives", async () => {
  const view = await mount(<ServerLogo name="my files" />);
  assert.equal(view.mcpLogos(), 0);
  assert.deepEqual(
    asked.map((request) => request.path),
    ["/local/mcp/servers/my%20files/icon"],
  );
  await asked[0]!.answer(PNG);
  assert.equal(view.image(), PNG);
  assert.equal(view.container.querySelector("img")?.getAttribute("alt"), "");
  assert.equal(view.mcpLogos(), 0);
});

void test("an account server is asked by its host only", async () => {
  await mount(<ServerLogo host="mcp.acme.com" />);
  assert.deepEqual(
    asked.map((request) => request.path),
    ["/local/mcp/icon?host=mcp.acme.com"],
  );
});

void test("the web app and a row with no server ask for nothing", async () => {
  const empty = await mount(<ServerLogo />);
  assert.equal(empty.mcpLogos(), 1);
  delete testWindow.__APP_ENV__;
  const web = await mount(<ServerLogo host="web.acme.com" />, <ServerLogo name="web" />);
  assert.equal(web.mcpLogos(), 2);
  assert.equal(asked.length, 0);
});

void test("an SVG shows only inside an image, so its script cannot run", async () => {
  const view = await mount(<ServerLogo name="vector" />);
  await asked[0]!.answer(SVG);
  assert.equal(view.image(), SVG);
  assert.equal(view.container.querySelectorAll("svg, script").length, 0);
});

void test("a logo that the browser cannot show becomes the MCP logo", async () => {
  const view = await mount(<ServerLogo name="damaged" />);
  await asked[0]!.answer(PNG);
  await React.act(async () => {
    view.container.querySelector("img")!.dispatchEvent(new dom.window.Event("error"));
  });
  assert.equal(view.image(), null);
  assert.equal(view.mcpLogos(), 1);
});

for (const [title, status] of [
  ["no logo", 200],
  ["a failed read", 500],
] as const) {
  void test(`${title} shows the MCP logo, and the next visit asks again`, async () => {
    const name = `retry-${status}`;
    const first = await mount(<ServerLogo name={name} />);
    await asked.shift()!.answer(null, status);
    assert.equal(first.mcpLogos(), 1);
    assert.equal(asked.length, 0);
    first.unmount();
    const second = await mount(<ServerLogo name={name} />);
    assert.equal(asked.length, 1);
    await asked[0]!.answer(PNG);
    assert.equal(second.image(), PNG);
  });
}

void test("one request serves each row and each later visit of a server", async () => {
  const first = await mount(<ServerLogo name="shared" />, <ServerLogo name="shared" />);
  assert.equal(asked.length, 1);
  await asked.shift()!.answer(PNG);
  assert.equal(first.container.querySelectorAll("img").length, 2);
  const second = await mount(<ServerLogo name="shared" />);
  assert.equal(second.image(), PNG);
  assert.equal(asked.length, 0);
});

void test("a new version of a server keeps the old logo until its own search ends", async () => {
  const view = await mount(<ServerLogo name="edited" version="a" />);
  await asked.shift()!.answer(PNG);
  await view.render(<ServerLogo name="edited" version="b" />);
  assert.equal(view.image(), PNG);
  assert.equal(asked.length, 1);
  await asked.shift()!.answer(SVG);
  assert.equal(view.image(), SVG);
  // A known version needs no search, and is then the one that stays.
  await view.render(<ServerLogo name="edited" version="a" />);
  assert.equal(view.image(), PNG);
  assert.equal(asked.length, 0);
  await view.render(<ServerLogo name="edited" version="c" />);
  assert.equal(view.image(), PNG);
  await asked[0]!.answer(null);
  assert.equal(view.image(), null);
  assert.equal(view.mcpLogos(), 1);
});

void test("a late answer for an old version does not replace the new result", async () => {
  const view = await mount(<ServerLogo name="late" version="a" />);
  await view.render(<ServerLogo name="late" version="b" />);
  await asked[1]!.answer(null);
  await asked[0]!.answer(PNG);
  assert.equal(view.image(), null);
});

void test("another server never shows the old server's logo", async () => {
  const view = await mount(<ServerLogo name="before" />);
  await asked.shift()!.answer(PNG);
  await view.render(<ServerLogo name="after" />);
  assert.equal(view.image(), null);
});

void test("at most three logos load at once, and each one gets its turn", async () => {
  const names = ["one", "two", "three", "four", "five"];
  const view = await mount(...names.map((name) => <ServerLogo key={name} name={name} />));
  assert.equal(asked.length, 3);
  // A failed read frees its place too.
  await asked[0]!.answer(null, 500);
  assert.equal(asked.length, 4);
  await asked[1]!.answer(PNG);
  assert.equal(asked.length, 5);
  for (const request of asked.slice(2)) await request.answer(PNG);
  assert.equal(view.container.querySelectorAll("img").length, 4);
});
