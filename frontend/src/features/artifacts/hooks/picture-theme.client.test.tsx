/*
 * Mounts the hook that gives the app's colors to the engine, on a fake engine in jsdom.
 * picture-theme.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { isDeepStrictEqual } from "node:util";
import * as React from "react";
import { JSDOM } from "jsdom";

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
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.assign(dom.window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });

/** The themes that the engine holds now. Each one counts only while its watch is open. */
const held = new Set<unknown[]>();
// test-preload.cjs gives each watch its own request.
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const watch = new URL(String(input)).pathname.split("/local/engine/v1/")[1];
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  if (watch === "visuals/watchTheme") held.add(args);
  const value = watch === "threads/watch" ? [{ id: "in-engine" }] : true;
  return new Response(
    new ReadableStream({
      start(stream) {
        stream.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`));
        init?.signal?.addEventListener("abort", () => {
          held.delete(args);
          stream.close();
        });
      },
    }),
  );
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { usePictureTheme } = await import("./use-picture-theme");
after(() => dom.window.close());

function Probe({ chatId }: { chatId: string | null }) {
  usePictureTheme(chatId);
  return null;
}
const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));
/** Makes the change, then waits until the engine holds `expected`, and a little more for a change too many. */
async function holds(change: () => void, expected: unknown[], message?: string) {
  await React.act(async () => {
    change();
    for (let i = 0; i < 100 && !isDeepStrictEqual([...held], expected); i++) await wait(20);
    await wait(60);
  });
  assert.deepEqual([...held], expected, message);
}

const root = createRoot(document.body.appendChild(document.createElement("div")));
// Also after a failed check: an open page tries again forever, and the process would not end.
afterEach(() => React.act(async () => root.unmount()));

void test("the engine holds the colors of the app for the chat on screen, and gets each change", async () => {
  const page = document.documentElement;
  page.style.setProperty("--background", "#ffffff");
  const light = { appearance: "light", colors: { "--background": "#ffffff" } };
  await holds(() => root.render(<Probe chatId="in-engine" />), [["in-engine", light]]);

  const dark = { appearance: "dark", colors: { "--background": "#1d1b1b" } };
  const toDark = () => {
    page.classList.add("dark");
    page.style.setProperty("--background", "#1d1b1b");
  };
  await holds(toDark, [["in-engine", dark]], "the new theme replaces the old one");

  const [watch] = held;
  await holds(() => page.setAttribute("data-other", ""), [["in-engine", dark]]);
  assert.ok(held.has(watch!), "the same colors are not sent again");

  await holds(() => root.render(<Probe chatId="elsewhere" />), [], "a chat outside the engine holds no theme");
});
