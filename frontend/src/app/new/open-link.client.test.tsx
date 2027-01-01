/*
 * Finds and opens the target of a link on a fake engine. open-link.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, beforeEach, test } from "node:test";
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
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  // The copy button animates its icon.
  SVGElement: dom.window.SVGElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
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
Object.assign(dom.window, {
  __APP_ENV__: { localMode: true },
  __APP_MESSAGES__: buildActiveCatalog("en"),
});

const { LOCAL_OWNER, saveLinkedDraft, storedDraft } = await import("@/features/agent-panel");
const { linkedDraft } = await import("@/features/prompt-links/link-note");
const { findTarget, losesDraft, openTarget } = await import("./open-link");

after(() => dom.window.close());

// jsdom does not load another page, so the test keeps the addresses.
const went: string[] = [];
const location = { replace: (to: string) => went.push(to), assign: (to: string) => went.push(to) };
globalThis.window = new Proxy(dom.window, {
  get: (page, key) => (key === "location" ? location : Reflect.get(page, key)),
}) as never;

const URL_7 = "https://github.com/acme/shop/pull/7";
const ADDRESS = { project: "p1", host: "github.com", repository: "acme/shop", number: 7, folder: "/work/shop" };
const pull = { url: URL_7, name: "acme/shop#7" };
const LINK = { text: "Review it", hidden: 0 };

let calls: Array<[string, ...unknown[]]> = [];
/** A fake engine: a string answer is the code of a refusal. */
function engine(answers: Record<string, unknown>) {
  calls = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({ state: "ready", message: null });
    calls.push([name, ...(JSON.parse(String(init?.body)) as { args: unknown[] }).args]);
    const value = answers[name] ?? null;
    return typeof value === "string"
      ? Response.json({ code: value, message: "raw" }, { status: 409 })
      : Response.json({ result: value });
  }) as typeof fetch;
}
beforeEach(() => {
  went.length = 0;
  localStorage.clear();
  sessionStorage.clear();
});

void test("a link finds its chat, and says when the chat is not here", async () => {
  engine({ "threads/linkTitles": [{ chatId: "c1", title: "The cart", folder: "" }] });
  const link = { ...LINK, chat: "c1" };
  assert.deepEqual(await findTarget(link), { kind: "chat", text: "Review it", id: "c1", title: "The cart" });
  assert.deepEqual(calls, [["threads/linkTitles", ["c1"]]]);
  engine({ "threads/linkTitles": [] });
  assert.equal(await findTarget(link), "no_chat");
  engine({ "threads/linkTitles": "disconnected" });
  assert.equal(await findTarget(link), "failed");
});

void test("a pull request opens its chat, or a new one in its project", async () => {
  const archived = { id: "c0", title: "Old", archived: true };
  engine({
    "pullReviews/locate": ADDRESS,
    "pullReviews/chats": [archived, { id: "c1", title: "The cart", archived: false }],
  });
  assert.deepEqual(await findTarget({ text: "", hidden: 0, pull }), {
    kind: "chat",
    text: "",
    id: "c1",
    title: "The cart",
  });
  engine({ "pullReviews/locate": ADDRESS, "pullReviews/chats": [archived] });
  assert.deepEqual(await findTarget({ text: "", hidden: 0, pull }), {
    kind: "checkout",
    text: URL_7,
    folder: "/work/shop",
  });
  // Finding only reads: no worktree exists before the user agrees.
  assert.deepEqual(calls.map(([name]) => name), ["pullReviews/locate", "pullReviews/chats"]);
});

void test("a pull request with no project here stays in the draft, and a bad one says why", async () => {
  engine({ "pullReviews/locate": "not_found" });
  const target = await findTarget({ ...LINK, pull });
  assert.deepEqual(target, { kind: "new", text: `Review it\n\n${URL_7}` });
  await openTarget({ ...LINK, pull }, target);
  assert.match(decodeURIComponent(went[0]!), /acme\/shop/);
  engine({ "pullReviews/locate": "invalid" });
  assert.equal(await findTarget({ ...LINK, pull }), "bad_pull");
  engine({ "pullReviews/locate": "disconnected" });
  assert.equal(await findTarget({ ...LINK, pull }), "failed");
});

void test("the text goes into the draft of its chat and sends nothing", async () => {
  engine({});
  const target = { kind: "chat" as const, text: "Go on", id: "c1", title: "The cart" };
  saveLinkedDraft(LOCAL_OWNER, "My words", localStorage);
  const mine = storedDraft(LOCAL_OWNER, localStorage);
  assert.equal(losesDraft(target), false, "the draft of the new chat is another one");
  await openTarget(LINK, target);
  assert.match(storedDraft(LOCAL_OWNER, localStorage, "c1")!, /Go on/);
  assert.equal(storedDraft(LOCAL_OWNER, localStorage), mine);
  assert.equal(linkedDraft(), "c1");
  assert.equal(losesDraft(target), true);
  assert.deepEqual(went, ["/chat?chat=c1"]);
  assert.deepEqual(calls, []);
});

void test("a link with no text keeps the draft of the chat it opens", async () => {
  engine({});
  saveLinkedDraft(LOCAL_OWNER, "My words", localStorage, "c1");
  const mine = storedDraft(LOCAL_OWNER, localStorage, "c1");
  const target = { kind: "chat" as const, text: "", id: "c1", title: "The cart" };
  assert.equal(losesDraft(target), false);
  await openTarget({ text: "", hidden: 0, pull }, target);
  assert.equal(storedDraft(LOCAL_OWNER, localStorage, "c1"), mine);
  assert.equal(linkedDraft(), null);
});

void test("a pull request gets its worktree only after the user agrees", async () => {
  const target = { kind: "checkout" as const, text: "Review it", folder: "/work/shop" };
  engine({ "pullRequests/prepare": "refused" });
  await openTarget({ ...LINK, pull }, target);
  assert.deepEqual([went, linkedDraft()], [[], null]);
  engine({ "pullRequests/prepare": { branch: "cart", worktreePath: "/work/cart" } });
  await openTarget({ ...LINK, pull }, target);
  assert.deepEqual(calls, [
    ["pullRequests/prepare", { folder: "/work/shop", reference: URL_7, workspace: "new-worktree" }],
  ]);
  assert.match(storedDraft(LOCAL_OWNER, localStorage)!, /Review it/);
  assert.equal(linkedDraft(), "new");
  assert.equal(went.length, 1);
});
