/*
 * Mounts the branch picker of a local chat in jsdom. chat-branch-picker.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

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
const { SessionProvider } = await import("next-auth/react");
const { noteEngineChat } = await import("@/features/local-engine/lib/chats");
const { ChatBranchPicker } = await import("./ChatBranchPicker");

after(() => dom.window.close());

const settle = (ms = 30) =>
  React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const click = async (el: Element | null | undefined) => {
  assert.ok(el);
  React.act(() => (el as HTMLElement).click());
  await settle();
};
const type = async (text: string, ms?: number) => {
  const input = document.querySelector("input");
  assert.ok(input);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set?.call(
      input,
      text,
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle(ms);
};
const button = (text: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find((el) =>
    el.textContent?.includes(text),
  );
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "content-type": "application/json" },
  });
let unmount = () => {};
afterEach(() => unmount());

const BRANCH = { remote: false, current: false, default: false, worktree_path: null };
const BRANCHES = {
  git: true,
  current: "main",
  base: "main",
  busy_chats: [] as string[],
  branches: [
    { ...BRANCH, name: "main", current: true, default: true },
    { ...BRANCH, name: "fix" },
    { ...BRANCH, name: "taken", worktree_path: "/tmp/taken" },
    { ...BRANCH, name: "far", remote: true },
  ],
};

/** Show the picker; the switch route gives `answer`. */
async function mount(
  state: unknown,
  answer: () => Response | Promise<Response> = () => json(state),
  engine?: typeof fetch,
) {
  const sent: unknown[] = [];
  globalThis.fetch = engine ?? ((async (_: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method !== "POST") return json(state);
    sent.push(JSON.parse(String(init.body)));
    return answer();
  }) as typeof fetch);
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <ChatBranchPicker chatId={engine ? "engine-1" : "chat-1"} busy={false} />
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
  };
  await settle();
  return { host, sent };
}

void test("a folder without Git shows no picker", async () => {
  const { host } = await mount({ ...BRANCHES, git: false, current: null, branches: [] });
  assert.equal(host.textContent, "");
});

void test("a pick switches the branch, and a branch of another worktree stays closed", async () => {
  const { host, sent } = await mount(BRANCHES, () => json({ ...BRANCHES, current: "fix" }));
  await click(host.querySelector("button"));
  assert.equal(button("far"), undefined);
  assert.equal(button("taken")?.disabled, true);
  await click(button("fix"));
  assert.deepEqual(sent, [{ branch: "fix", create: false }]);
  assert.match(host.textContent ?? "", /fix/);
});

void test("a switch shows its new branch also when the list opened again before it ended", async () => {
  let release = (_: Response) => {};
  const { host } = await mount(BRANCHES, () => new Promise((resolve) => (release = resolve)));
  const trigger = host.querySelector("button");
  await click(trigger);
  await click(button("fix"));
  await click(trigger);
  await click(trigger);
  release(json({ ...BRANCHES, current: "fix" }));
  await settle();
  assert.match(host.textContent ?? "", /fix/);
});

void test("an engine chat moves to the worktree of a picked branch", async () => {
  const chat = { id: "engine-1", title: "", folder: "/shop", worktreePath: null, status: "idle" };
  noteEngineChat(chat as never);
  const refs = [
    { name: "main", isRemote: false, current: true, isDefault: true, worktreePath: null },
    { name: "taken", isRemote: false, current: false, isDefault: false, worktreePath: "/tmp/taken" },
  ];
  const calls: unknown[] = [];
  const { host } = await mount(null, undefined, (async (input, init) => {
    const method = String(input).split("/v1/")[1];
    if (method === "worktrees/move") calls.push(JSON.parse(String(init?.body)).args);
    const moved = { ...chat, worktreePath: "/tmp/taken" };
    return json({ result: method === "worktrees/listRefs" ? refs : { chat: moved } });
  }) as typeof fetch);
  await click(host.querySelector("button"));
  await click(button("taken"));
  assert.deepEqual(calls, [["engine-1", "/tmp/taken"]]);
  assert.match(host.textContent ?? "", /taken/);
});

void test("a new name makes a branch only from its own button", async () => {
  const { host, sent } = await mount(BRANCHES);
  await click(host.querySelector("button"));
  await type("new-idea");
  const input = document.querySelector("input");
  React.act(() => {
    input?.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
    );
  });
  await settle();
  assert.deepEqual(sent, []);
  const rows = document.querySelectorAll<HTMLElement>("[data-radix-popper-content-wrapper] button");
  await click([...rows].at(-1));
  assert.deepEqual(sent, [{ branch: "new-idea", create: true }]);
});

void test("no branch changes while a chat works in the folder", async () => {
  const { host } = await mount({ ...BRANCHES, busy_chats: ["Other"] });
  await click(host.querySelector("button"));
  assert.equal(button("fix")?.disabled, true);
  assert.ok(document.querySelector("[role=status]"));
});

void test("a refused switch shows the reason and keeps the list open", async () => {
  const { host } = await mount(BRANCHES, () =>
    json({ detail: "Your changes would be lost.", code: "x" }, 409),
  );
  await click(host.querySelector("button"));
  await click(button("fix"));
  assert.match(document.querySelector("[role=alert]")?.textContent ?? "", /would be lost/);
});

void test("a link that only reads shows the branches and switches to none", async () => {
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  try {
    const { host } = await mount(BRANCHES);
    await click(host.querySelector("button"));
    assert.equal(button("fix")?.disabled, true);
    await type("new-branch");
    assert.equal(button("new-branch")?.disabled, true);
  } finally {
    page.__APP_ENV__ = before;
  }
});
