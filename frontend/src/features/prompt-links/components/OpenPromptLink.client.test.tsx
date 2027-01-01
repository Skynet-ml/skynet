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
import type { OpenPromptLink as PromptLinkPage } from "./OpenPromptLink";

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

type Props = React.ComponentProps<typeof PromptLinkPage>;

const { createRoot } = await import("react-dom/client");
const { OpenPromptLink } = await import("./OpenPromptLink");
const { makePromptLink } = await import("../prompt-link");
const { keepHash } = await import("@/shared/lib/kept-hash");
const { msg } = await import("@/shared/lib/messages");

after(() => dom.window.close());

let unmount = () => {};
afterEach(() => unmount());

async function mount(
  link: string,
  {
    ready = true,
    draft = false,
    available = async () => ready,
    inApp = false,
    find,
    used,
  }: {
    ready?: boolean;
    draft?: boolean | (() => boolean);
    available?: Props["available"];
    inApp?: boolean;
    find?: Props["find"];
    used?: Props["onUse"];
  } = {},
) {
  dom.window.history.replaceState(null, "", link);
  const calls: unknown[] = [];
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  await React.act(async () =>
    root.render(
      <React.StrictMode>
        <OpenPromptLink
          available={available}
          hasDraft={typeof draft === "function" ? draft : () => draft}
          inApp={inApp}
          find={find}
          onUse={(prompt, target) => {
            calls.push(prompt);
            return used?.(prompt, target);
          }}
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

void test("a draft that another tab saves while the dialog is open gets the warning before it goes", async () => {
  let draft = false;
  const calls = await mount(link("Fix it"), { draft: () => draft });
  assert.ok(!document.body.textContent!.includes(msg("prompt_links.has_draft")));
  draft = true;
  press(msg("prompt_links.use"));
  await React.act(async () => {});
  assert.deepEqual(calls, []);
  assert.ok(document.body.textContent!.includes(msg("prompt_links.has_draft")));
  press(msg("prompt_links.replace"));
  await React.act(async () => {});
  assert.equal(calls.length, 1);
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

const shown = (text: string) => assert.ok(document.body.textContent!.includes(text), text);
const button = (text: string) =>
  [...document.querySelectorAll("button")].find((el) => el.textContent === text);
const PULL = `https://example.test/new#${new URLSearchParams({ pr: "acme/shop#7" })}`;

void test("a pull request link says what happens, and its button waits while the chat opens", async () => {
  let done = () => {};
  const targets: unknown[] = [];
  const target = { kind: "checkout" as const, text: "the draft", folder: "/work/shop" };
  const calls = await mount(PULL, {
    find: async () => target,
    used: (_, at) => {
      targets.push(at);
      return new Promise<void>((resolve) => (done = resolve));
    },
  });
  shown("acme/shop#7");
  shown("the draft");
  shown(msg("prompt_links.body_checkout"));
  assert.deepEqual(calls, []);
  press(msg("prompt_links.use"));
  assert.deepEqual(targets, [target]);
  assert.equal(button(msg("prompt_links.use"))!.disabled, true);
  await React.act(async () => done());
  assert.equal(button(msg("prompt_links.use"))!.disabled, false);
});

void test("a link to a chat names the chat, and a link with no text only opens it", async () => {
  await mount(`https://example.test/new#${new URLSearchParams({ chat: "c1", prompt: "Go on" })}`, {
    find: async ({ text }) => ({ kind: "chat", text, id: "c1", title: "Fix the cart" }),
  });
  shown("Fix the cart");
  shown(msg("prompt_links.body_chat"));
  assert.ok(button(msg("prompt_links.use")));
  unmount();
  await mount(PULL, { find: async () => ({ kind: "chat", text: "", id: "c1", title: "Fix the cart" }) });
  shown(msg("prompt_links.body_open_chat"));
  assert.ok(button(msg("prompt_links.open_chat")));
});

void test("a link whose target is not here says why", async () => {
  await mount(PULL, { find: async () => "no_chat" });
  shown(msg("prompt_links.error_no_chat"));
});

void test("the newest link wins when its chat is found first", async () => {
  const found: Array<() => void> = [];
  await mount(link("first prompt"), {
    find: ({ text }) => new Promise((done) => found.push(() => done({ kind: "new", text }))),
  });
  await comesIn(link("second prompt"));
  await React.act(async () => found[1]!());
  await React.act(async () => found[0]!());
  shown("second prompt");
});

const box = () => document.querySelector<HTMLInputElement>("input[type=checkbox]")!;
const tick = () => React.act(async () => box().click());

void test("a remembered choice opens the app once for each link, and the box takes it back", async () => {
  let calls = await mount(link("one"), { inApp: true });
  await tick();
  assert.deepEqual(calls, [], "a tick opens nothing");
  unmount();
  calls = await mount(link("two"), { inApp: true });
  assert.deepEqual(calls, [], "a tick without a press is no choice");
  await tick();
  await React.act(async () => button(msg("prompt_links.open_app"))!.click());
  assert.equal(calls.length, 1);
  unmount();
  calls = await mount(link("three"), { inApp: true });
  assert.equal(calls.length, 1);
  shown("three");
  assert.equal(box().checked, true);
  await tick();
  unmount();
  calls = await mount(link("four"), { inApp: true });
  assert.deepEqual(calls, []);
});

void test("a remembered choice still waits when the text had hidden characters", async () => {
  localStorage.setItem("skynet:prompt-link-app", "1");
  const calls = await mount(link("Fix\u200B it"), { inApp: true });
  localStorage.clear();
  assert.deepEqual(calls, []);
});
