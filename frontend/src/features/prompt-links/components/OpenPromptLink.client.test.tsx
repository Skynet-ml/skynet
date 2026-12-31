/*
 * Mounts the page part of a prompt link in jsdom. OpenPromptLink.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
 */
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

const { createRoot } = await import("react-dom/client");
const { OpenPromptLink } = await import("./OpenPromptLink");
const { makePromptLink } = await import("../prompt-link");
const { keepHash } = await import("@/shared/lib/kept-hash");
const { msg } = await import("@/shared/lib/messages");

after(() => dom.window.close());

let unmount = () => {};
afterEach(() => unmount());

async function mount(link: string, { ready = true, draft = false, available = async () => ready, inApp = false } = {}) {
  dom.window.history.replaceState(null, "", link);
  const calls: unknown[] = [];
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  await React.act(async () =>
    root.render(
      <React.StrictMode>
        <OpenPromptLink
          available={available}
          hasDraft={() => draft}
          inApp={inApp}
          onUse={(prompt) => calls.push(prompt)}
          onLeave={() => calls.push("leave")}
        />
      </React.StrictMode>,
    ),
  );
  unmount = () => React.act(() => root.unmount());
  return calls;
}
const press = (text: string) => {
  const button = [...document.querySelectorAll("button")].find((el) => el.textContent === text);
  assert.ok(button, text);
  React.act(() => button.click());
};
const link = (text: string, repo?: string) =>
  makePromptLink("https://example.test", text, { repo, cli: "Codex", model: "m" })!;

void test("a link that waited for a sign-in shows its prompt once", async () => {
  keepHash(new URL(link("after the sign-in")).hash);
  await mount("/new");
  assert.ok(document.body.textContent!.includes("after the sign-in"));
  unmount();
  await mount("/new");
  assert.ok(!document.body.textContent!.includes("after the sign-in"));
});

void test("the prompt shows, leaves the address, and waits for the user", async () => {
  const calls = await mount(link("/clear the cache", "owner/name"));
  assert.match(document.body.textContent!, /\/clear the cache/);
  assert.equal(dom.window.location.href, "https://example.test/new");
  assert.deepEqual(calls, []);
  press(msg("prompt_links.use"));
  assert.deepEqual(calls, [{ text: "/clear the cache", hidden: 0, repo: "owner/name", cli: "Codex", model: "m" }]);
});

void test("the hosted site shows the prompt and opens the app only after a press", async () => {
  const calls = await mount(link("Fix it\u200B", "owner/name"), { inApp: true });
  assert.match(document.body.textContent!, /Fix it/);
  assert.ok(document.body.textContent!.includes(msg("prompt_links.app_body")));
  assert.ok(document.body.textContent!.includes(msg("prompt_links.hidden", { count: 1 })));
  assert.equal(document.querySelector("a")?.getAttribute("href"), "/download");
  assert.deepEqual(calls, []);
  press(msg("prompt_links.open_app"));
  assert.deepEqual(calls, [{ text: "Fix it", hidden: 1, repo: "owner/name", cli: "Codex", model: "m" }]);
});

void test("a draft that is there gets a warning, and Cancel changes nothing", async () => {
  const calls = await mount(link("Fix it"), { draft: true });
  assert.ok(document.body.textContent!.includes(msg("prompt_links.has_draft")));
  press(msg("prompt_links.cancel"));
  assert.deepEqual(calls, ["leave"]);
});

void test("a link with no text says why", async () => {
  await mount("https://example.test/new");
  assert.ok(document.body.textContent!.includes(msg("prompt_links.error_no_text")));
});

void test("without the local engine nothing of the link shows", async () => {
  const calls = await mount(link("Fix it"), { ready: false });
  assert.ok(!document.body.textContent!.includes("Fix it"));
  assert.deepEqual(calls, ["leave"]);
});

/** What the desktop app does with a link while this page is open. */
const comesIn = (address: string) =>
  React.act(async () => {
    dom.window.location.hash = new URL(address).hash;
    await new Promise((done) => setTimeout(done, 20));
  });

void test("a second link on the open page replaces the first and leaves the address", async () => {
  const calls = await mount(link("first prompt"));
  await comesIn(link("second prompt", "owner/name"));
  assert.ok(!document.body.textContent!.includes("first prompt"));
  assert.equal(dom.window.location.href, "https://example.test/new");
  press(msg("prompt_links.use"));
  assert.deepEqual(calls, [{ text: "second prompt", hidden: 0, repo: "owner/name", cli: "Codex", model: "m" }]);
});

void test("the newest link wins when the answers come in the wrong order", async () => {
  const answers: Array<(ready: boolean) => void> = [];
  const available = () => new Promise<boolean>((done) => answers.push(done));
  await mount(link("first prompt"), { available });
  await comesIn(link("second prompt"));
  assert.equal(answers.length, 2);
  await React.act(async () => answers[1]!(true));
  await React.act(async () => answers[0]!(true));
  assert.ok(document.body.textContent!.includes("second prompt"));
  assert.ok(!document.body.textContent!.includes("first prompt"));
});
