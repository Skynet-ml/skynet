/*
 * Mounts the pull request follow-up list in jsdom: the switch, the stop reason
 * and a refused change. pull-request-follow-ups.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { ChatPullRequest } from "@/shared/lib/api";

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
  // The branch chip's tooltip measures its trigger; jsdom has no ResizeObserver.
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
const { PullRequestFollowUps } = await import("./PullRequestFollowUps");
const { noteEngineChat } = await import("@/features/local-engine/lib/chats");

after(() => dom.window.close());

const OPTIONS = { model: "some-model", reasoning_effort: "high", locale: "he" };
const pull = (over: Partial<ChatPullRequest> = {}): ChatPullRequest => ({
  id: "pull-1",
  repository: "acme/shop",
  number: 7,
  url: "https://github.com/acme/shop/pull/7",
  branch: "skynet/fix",
  follow_up: false,
  stopped: null,
  ...over,
});

interface Call {
  method: string;
  path: string;
  body: unknown;
}

/** Answer the two routes from `stored`, and keep the calls. */
function serve(stored: ChatPullRequest[], refusal?: { status: number; message: string }) {
  const calls: Call[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const { pathname } = new URL(String(input), "https://example.test");
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, path: pathname.replace(/^.*\/agent/, "/agent"), body });
    if (method === "PUT" && refusal)
      return new Response(JSON.stringify({ detail: refusal.message }), {
        status: refusal.status,
        headers: { "content-type": "application/json" },
      });
    if (method === "PUT") stored[0] = { ...stored[0]!, follow_up: body.follow_up, stopped: null };
    return new Response(JSON.stringify(method === "PUT" ? stored[0] : { items: stored }), {
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return calls;
}

const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 30)));

async function mount(busy = false, chatId = "chat-1") {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const render = async (now: boolean) => {
    React.act(() =>
      root.render(<PullRequestFollowUps chatId={chatId} busy={now} options={OPTIONS} />),
    );
    await settle();
  };
  await render(busy);
  const toggle = async () => {
    React.act(() => host.querySelector<HTMLElement>("[role=switch]")!.click());
    await settle();
  };
  const unmount = () => {
    React.act(() => root.unmount());
    host.remove();
  };
  const isOn = () => host.querySelector("[role=switch]")?.getAttribute("aria-checked");
  return { host, render, toggle, unmount, isOn };
}

void test("the list is read when a turn ends, and the switch says what it approves", async () => {
  const stored: ChatPullRequest[] = [];
  const calls = serve(stored);
  const view = await mount();
  assert.equal(view.host.textContent, "", "a chat with no pull request shows nothing");
  await view.render(true);
  stored.push(pull());
  assert.equal(calls.length, 1, "a running turn starts no read");
  await view.render(false);
  assert.equal(view.isOn(), "false", "follow-up starts off");
  const link = view.host.querySelector("a")!;
  assert.equal(link.getAttribute("href"), "https://github.com/acme/shop/pull/7");
  assert.equal(link.querySelector("bdi")?.dir, "ltr");
  const text = document.getElementById(
    view.host.querySelector("[role=switch]")!.getAttribute("aria-describedby")!,
  );
  assert.match(text?.textContent ?? "", /Without asking, it runs commands and pushes.*skynet\/fix/);
  assert.match(
    text?.textContent ?? "",
    /never pushes changes to CI files.*stops when this chat has/,
  );
  assert.equal(text?.querySelector("bdi")?.dir, "ltr");
  view.unmount();
});

void test("a follow-up that needs the user says why it stopped", async () => {
  for (const [stopped, reason] of [
    ["ci_files", /does not change CI files.*yourself in this chat/],
    ["unpublished", /not in the pull request/],
  ] as const) {
    serve([pull({ stopped })]);
    const view = await mount();
    assert.match(view.host.querySelector("[role=status]")?.textContent ?? "", reason);
    view.unmount();
  }
});

void test("a chat with saved variables says that comments start no turn, and follow-up stays on", async () => {
  serve([pull({ follow_up: true, stopped: "comments" })]);
  const view = await mount();
  assert.equal(view.isOn(), "true");
  assert.match(
    view.host.querySelector("[role=status]")?.textContent ?? "",
    /does not react to comments in this chat.*saved variables.*GitHub/,
  );
  assert.match(view.host.textContent ?? "", /does not react to comments when this chat has/);
  view.unmount();
});

void test("the switch sends the chat's options, and a new start clears the stop reason", async () => {
  const calls = serve([pull({ stopped: "limit" })]);
  const view = await mount();
  assert.match(view.host.querySelector("[role=status]")?.textContent ?? "", /limit of 5 turns/);
  await view.toggle();
  const put = calls.find((call) => call.method === "PUT");
  assert.deepEqual(put, {
    method: "PUT",
    path: "/agent/pull-requests/pull-1/follow-up",
    body: { follow_up: true, ...OPTIONS },
  });
  assert.equal(view.isOn(), "true");
  assert.equal(view.host.querySelector("[role=status]"), null);
  await view.toggle();
  assert.equal(view.isOn(), "false");
  view.unmount();
});

void test("a refused change keeps the switch off and shows the server's reason", async () => {
  serve([pull()], { status: 409, message: "Another person can edit this chat." });
  const view = await mount();
  await view.toggle();
  assert.equal(view.isOn(), "false");
  assert.equal(
    view.host.querySelector("[role=alert]")?.textContent,
    "Another person can edit this chat.",
  );
  view.unmount();
});

/** Hold each answer of `serve` until its release, also when the caller aborted the read. */
function hold(method: string) {
  const answer = globalThis.fetch;
  const releases: Array<() => void> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await answer(input, { ...init, signal: undefined });
    if ((init?.method ?? "GET") === method)
      await new Promise<void>((release) => releases.push(release));
    return response;
  }) as typeof fetch;
  return releases;
}

void test("a list from before a turn does not replace the newer list", async () => {
  const stored = [pull()];
  serve(stored);
  const releases = hold("GET");
  const view = await mount();
  await view.render(true);
  stored[0] = pull({ follow_up: true });
  await view.render(false);
  assert.equal(releases.length, 2);
  releases[1]!();
  await settle();
  assert.equal(view.isOn(), "true");
  releases[0]!();
  await settle();
  assert.equal(view.isOn(), "true");
  view.unmount();
});

void test("a local chat reads its own texts, without the web's copy and connection", async () => {
  const env = window as unknown as { __APP_ENV__?: unknown };
  env.__APP_ENV__ = { localMode: true };
  serve([pull({ stopped: "disconnected" })]);
  const view = await mount();
  assert.match(view.host.textContent ?? "", /agent\.follow_up\.explanation\.local|merge conflict/);
  assert.match(
    view.host.querySelector("[role=status]")?.textContent ?? "",
    /agent\.follow_up\.stopped\.disconnected\.local|gh auth login/,
  );
  view.unmount();
  delete env.__APP_ENV__;
});

void test("a chat of the local engine shows no follow-up and reads none: the engine has its own watch", async () => {
  noteEngineChat({ id: "engine-chat" } as never);
  const calls = serve([pull({ follow_up: true })]);
  const view = await mount(false, "engine-chat");
  assert.equal(view.host.textContent, "");
  assert.deepEqual(calls, []);
  view.unmount();
});

void test("a second click during a save sends no second change", async () => {
  const calls = serve([pull()]);
  const releases = hold("PUT");
  const view = await mount();
  await view.toggle();
  await view.toggle();
  assert.equal(calls.filter((call) => call.method === "PUT").length, 1);
  releases[0]!();
  await settle();
  assert.equal(view.isOn(), "true");
  view.unmount();
});
