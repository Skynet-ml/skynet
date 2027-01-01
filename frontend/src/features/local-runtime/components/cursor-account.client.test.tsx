/* Mounts the Cursor account in jsdom on a fake engine. cursor-account.render.test.ts spawns it through jiti. */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  DocumentFragment: dom.window.DocumentFragment,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  customElements: dom.window.customElements,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
dom.window.matchMedia = matchMedia;
Object.assign(globalThis, { matchMedia });
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");
dom.window.__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };
Object.assign(globalThis, { BroadcastChannel: undefined });


const KEY = "made-up-cursor-key";
let account: Record<string, unknown> | null = null;
let calls: Array<{ method: string; args: unknown[] }> = [];
let refuse: { status: number; code: string } | null = null;
/** Writes one line to the open sign-in; null ends it. */
let write: (line: Record<string, unknown> | null) => void = () => {};
const cursor = (signIn: string, more: Record<string, unknown> = {}, email: string | null = null) => ({
  account: "cursor", name: "Cursor", email, installed: true, signIn, cursor: { sdkMissing: false, usesKey: false, usageAllowed: false, ...more },
});

globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input));
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  if (pathname === "/local/engine/status") return json({ state: "ready", message: null });
  const method = pathname.replace("/local/engine/v1/", "");
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  if (method === "providers/list") return json({ result: account ? [account] : [] });
  if (method === "models/list") return json({ result: [{ name: "Composer Test" }] });
  calls.push({ method, args });
  if (method === "providers/signIn") {
    const encoder = new TextEncoder();
    return new Response(
      new ReadableStream({
        start(controller) {
          write = (line) => (line ? controller.enqueue(encoder.encode(`${JSON.stringify(line)}\n`)) : controller.close());
          write({ type: "session", id: "s1" });
        },
      }),
    );
  }
  if (refuse) return json({ code: refuse.code, message: KEY, reason: null }, refuse.status);
  if (method === "providers/setApiKey") account = cursor("signed_in", { usesKey: true }, "one@example.invalid");
  if (method === "providers/signOut") account = cursor("signed_out");
  return json({ result: null });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { PROVIDERS_CHANGED_EVENT } = await import("../lib/add-provider");
const { CursorAccount } = await import("./CursorAccount");

after(() => dom.window.close());
let unmount = () => {};
afterEach(() => {
  unmount();
  document.body.innerHTML = "";
  calls = [];
  refuse = null;
});
const settle = () => new Promise((done) => setTimeout(done, 30));
async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<CursorAccount />));
  await React.act(settle);
  unmount = () => React.act(() => root.unmount());
  return container;
}
const text = () => document.body.textContent ?? "";
const button = (name: string) =>
  [...document.querySelectorAll("button")].find((item) => item.textContent?.trim() === name);
const click = (name: string) =>
  React.act(async () => {
    const found = button(name);
    assert.ok(found, `no button ${name} in ${text()}`);
    found.click();
    await settle();
  });
const typeKey = (value: string) =>
  React.act(async () => {
    const field = document.querySelector("input")!;
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });

void test("an engine that has no Cursor account shows nothing", async () => {
  account = null;
  assert.equal((await mount()).textContent, "");
});

void test("a key signs in, is not kept on the page, and a sign-out removes it", async () => {
  account = cursor("signed_out");
  let changes = 0;
  const count = () => (changes += 1);
  window.addEventListener(PROVIDERS_CHANGED_EVENT, count);
  const page = await mount();
  assert.equal(document.querySelector("input")!.type, "password");
  assert.match(text(), /goes to Cursor/);
  await typeKey(` ${KEY} `);
  await click("Save the key");
  assert.deepEqual(calls, [{ method: "providers/setApiKey", args: ["cursor", KEY] }]);
  assert.match(text(), /one@example\.invalid/);
  assert.match(text(), /Composer Test/);
  assert.ok(!page.innerHTML.includes(KEY));
  assert.equal(changes, 1);
  await click("Remove the key");
  assert.deepEqual(calls.at(-1), { method: "providers/signOut", args: ["cursor"] });
  assert.equal(document.querySelector("input")!.value, "");
  assert.equal(changes, 2);
  window.removeEventListener(PROVIDERS_CHANGED_EVENT, count);
});

void test("a key that is not one, a failed save and a key that Cursor refused each say so", async () => {
  account = cursor("signed_out");
  await mount();
  refuse = { status: 400, code: "invalid" };
  await typeKey("x");
  await click("Save the key");
  assert.match(text(), /This is not an API key/);
  refuse = { status: 503, code: "disconnected" };
  await click("Save the key");
  assert.match(text(), /The key did not save/);
  assert.ok(!text().includes(KEY));
  unmount();
  account = cursor("signed_out", { usesKey: true });
  await mount();
  assert.match(text(), /Cursor did not accept the key/);
  assert.ok(button("Remove the key"));
});

void test("without the SDK the card says what does not work and why, and offers only the key", async () => {
  account = cursor("signed_out", { sdkMissing: true });
  await mount();
  assert.match(text(), /need the Cursor SDK, and it is not part of this app yet: its licence reserves all rights/);
  assert.equal(button("Sign in with the browser"), undefined);
  assert.ok(button("Save the key"));
});

void test("the browser sign-in opens nothing by itself, and a cancelled one changes nothing later", async () => {
  account = cursor("signed_out");
  const opened: unknown[] = [];
  dom.window.open = ((url: string) => void opened.push(url)) as never;
  await mount();
  await click("Sign in with the browser");
  const line = (value: unknown) =>
    React.act(async () => {
      write({ type: "value", value });
      await settle();
    });
  await line({ type: "browser", url: "https://cursor.example.invalid/login" });
  assert.deepEqual(opened, []);
  await click("Open the page");
  assert.deepEqual(opened, ["https://cursor.example.invalid/login"]);
  const old = write;
  await click("Cancel");
  assert.ok(calls.at(-1)!.method.endsWith("/sessions/s1/cancel"));
  await click("Sign in with the browser");
  const second = write;
  write = old;
  await line({ type: "failed" });
  assert.ok(button("Cancel"), "the second sign-in goes on");
  assert.doesNotMatch(text(), /did not finish/);
  write = second;
  account = cursor("signed_in");
  await line({ type: "done" });
  assert.ok(button("Sign out of Cursor"));
  write(null);
  old(null);
});

void test("a failed browser sign-in says so", async () => {
  account = cursor("signed_out");
  await mount();
  await click("Sign in with the browser");
  await React.act(async () => {
    write({ type: "value", value: { type: "failed" } });
    await settle();
  });
  assert.match(text(), /The sign-in did not finish/);
  write(null);
});
