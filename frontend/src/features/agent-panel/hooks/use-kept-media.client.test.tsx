/*
 * Mounts useKeptMedia with the real useChatMedia in jsdom. A new page load is
 * a new mount. use-kept-media.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "https://api.example.test", localMode: true };
after(() => dom.window.close());

let status = 200;
let answer: Promise<void> | null = null;
globalThis.fetch = (async () => {
  await answer;
  return status === 200
    ? new Response(new Uint8Array(3), { headers: { "content-type": "image/png" } })
    : new Response(null, { status });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { useChatMedia } = await import("./use-chat-media");
const { useKeptMedia } = await import("./use-kept-media");
const { recordKey, forgetChatDraft, chatSlot, NEW_CHAT_SLOT } = await import("../lib/composer-drafts");
const { rememberSource, sourceOf } = await import("@/features/snap-shot/sources");
const { rememberMedia } = await import("../lib/chat-media");

const OWNER = "local";
const record = (slot: string) => recordKey(OWNER, `media:${slot}`);
const SOURCE = { app: "Notes", title: "Plan", capturedAt: "2026-12-30T10:00:00.000Z" };
const FILE = { id: "m1", name: "screenshot-kept.png", kind: "image" as const };

let media: ReturnType<typeof useChatMedia>;
function Draft({ id, chat, blank = true, on = true }: { id: string; chat: string | null; blank?: boolean; on?: boolean }) {
  media = useChatMedia(id);
  useKeptMedia(media, id, on ? { owner: OWNER, conversationId: chat, blank } : null);
  return null;
}

let close: (() => Promise<void>) | null = null;
afterEach(async () => {
  await close?.();
  close = null;
  status = 200;
  localStorage.clear();
});
const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 20)));

async function open(node: React.ReactElement) {
  await close?.();
  const root = createRoot(document.createElement("div"));
  await React.act(async () => root.render(node));
  await settle();
  close = () => React.act(async () => root.unmount());
  return async (next: React.ReactElement) => {
    await React.act(async () => root.render(next));
    await settle();
  };
}
const add = async (id: string) => {
  rememberMedia(FILE);
  await React.act(async () => media.adopt([{ ...FILE, url: "" }], id));
  await settle();
};

void test("a file and its window come back after a restart, and a removed file does not", async () => {
  rememberSource(FILE.name, SOURCE);
  await open(<Draft id="a" chat="c1" />);
  await add("a");
  const saved = JSON.parse(localStorage.getItem(record(chatSlot("c1")))!);
  assert.deepEqual(saved, [{ ...FILE, source: SOURCE }]);

  await open(<Draft id="b" chat="c1" />);
  assert.deepEqual(media.tiles.map(({ name }) => name), [FILE.name]);
  assert.deepEqual(sourceOf(FILE.name), SOURCE);
  await React.act(async () => media.clear([]));
  await settle();
  assert.equal(localStorage.getItem(record(chatSlot("c1"))), null);
});

void test("the file follows a new chat that gets its id, and a deleted chat takes it along", async () => {
  const show = await open(<Draft id="a" chat={null} />);
  await add("a");
  assert.ok(localStorage.getItem(record(NEW_CHAT_SLOT)));
  await show(<Draft id="a" chat="c2" />);
  assert.equal(localStorage.getItem(record(NEW_CHAT_SLOT)), null);
  assert.ok(localStorage.getItem(record(chatSlot("c2"))));
  forgetChatDraft("c2");
  assert.equal(localStorage.getItem(record(chatSlot("c2"))), null);
});

void test("a new chat that gets its id during the check takes the file along", async () => {
  localStorage.setItem(record(NEW_CHAT_SLOT), JSON.stringify([{ ...FILE, id: "m3" }]));
  let finish = () => {};
  answer = new Promise((done) => { finish = done; });
  const show = await open(<Draft id="a" chat={null} />);
  await show(<Draft id="a" chat="c3" />);
  finish();
  answer = null;
  await settle();
  assert.deepEqual(media.tiles.map(({ name }) => name), [FILE.name]);
  assert.equal(localStorage.getItem(record(NEW_CHAT_SLOT)), null);
  assert.ok(localStorage.getItem(record(chatSlot("c3"))));
});

void test("another chat does not take or delete the files of the first", async () => {
  const show = await open(<Draft id="a" chat="c1" />);
  await add("a");
  await show(<Draft id="b" chat="c2" />);
  assert.equal(media.tiles.length, 0);
  assert.ok(localStorage.getItem(record(chatSlot("c1"))));
  assert.equal(localStorage.getItem(record(chatSlot("c2"))), null);
});

void test("a file that the store no longer has is dropped; one that does not answer stays", async () => {
  localStorage.setItem(record(chatSlot("c1")), JSON.stringify([{ ...FILE, id: "m2" }]));
  status = 503;
  await open(<Draft id="a" chat="c1" />);
  assert.equal(media.tiles.length, 1);
  assert.ok(localStorage.getItem(record(chatSlot("c1"))));
  status = 404;
  await open(<Draft id="b" chat="c1" />);
  assert.equal(media.tiles.length, 0);
  assert.equal(localStorage.getItem(record(chatSlot("c1"))), null);
});

void test("the web app keeps nothing", async () => {
  await open(<Draft id="a" chat="c1" on={false} />);
  await add("a");
  assert.equal(localStorage.length, 0);
});
