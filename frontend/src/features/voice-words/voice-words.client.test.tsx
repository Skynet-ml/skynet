/* The word lists that dictation writes, on a mounted page. voice-words.render.test.ts spawns it through jiti. */
import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/", pretendToBeVisual: true });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  // The provider-logo styles read these from the global scope when they load.
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
dom.window.matchMedia = globalThis.matchMedia;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true },
});

const word = (term: string) => ({ term, aliases: ["sky net"] });
const GENERAL = [word("Skynet")];
const PROJECTS: Record<string, unknown[]> = { "/one": [word("SkyNet One")], "/two": [word("SkyNet Two")] };
/** The answers for a folder that wait until the test lets them go. */
const held = new Map<string, () => void>();
let hold: string[] = [];

globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  if (!path.endsWith("/voiceWords/list")) return Response.json({ on: true, ready: true, state: "ready" });
  const folder = JSON.stringify(init?.body ?? "").match(/\/(one|two)/)?.[0];
  if (folder && hold.includes(folder)) await new Promise<void>((resolve) => held.set(folder, resolve));
  return Response.json({ result: folder ? PROJECTS[folder] : GENERAL });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { useVoiceWords } = await import("./use-voice-words");
const { cleanDictation } = await import("@/shared/ui/agent/dictation-cleanup");

function Chat({ folder }: { folder: string | null }) {
  useVoiceWords(folder);
  return null;
}
const settle = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 60)));
const written = () => cleanDictation("open sky net", "en", true);

async function mounted(body: (show: (folder: string | null) => Promise<void>) => Promise<void>) {
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  const show = async (folder: string | null) => {
    await React.act(async () => root.render(<Chat folder={folder} />));
    await settle();
  };
  try {
    await body(show);
  } finally {
    await React.act(async () => root.unmount());
  }
}

beforeEach(() => {
  hold = [];
  held.clear();
});
after(() => dom.window.close());

void test("the words of the open chat's project come before the general ones, and go with the chat", () =>
  mounted(async (show) => {
    await show(null);
    assert.equal(written(), "open Skynet");
    await show("/one");
    assert.equal(written(), "open SkyNet One");
    await show(null);
    assert.equal(written(), "open Skynet");
  }));

void test("a late answer for the project of an earlier chat does not change the open one", () =>
  mounted(async (show) => {
    hold = ["/one"];
    await show("/one");
    await show("/two");
    assert.equal(written(), "open SkyNet Two");
    held.get("/one")!();
    await settle();
    assert.equal(written(), "open SkyNet Two");
  }));
