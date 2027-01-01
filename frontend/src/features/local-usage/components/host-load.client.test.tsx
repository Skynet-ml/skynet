import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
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
  NodeList: dom.window.NodeList,
  localStorage: dom.window.localStorage,
  FocusEvent: dom.window.FocusEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  PointerEvent: dom.window.MouseEvent,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

const calls: Array<{ call: string; args: unknown[] }> = [];
const state = "on";
/** The answers of the engine's methods; a method without an answer fails. */
let engine: Record<string, (...args: never[]) => unknown> = {};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.replace(/^\/local\/engine\/(v1\/)?/, "");
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (path === "status") return json({ state });
  const { args } = JSON.parse(String(init!.body)) as { args: never[] };
  calls.push({ call: path, args });
  const answer = engine[path];
  return answer ? json({ result: answer(...args) }) : json({ code: "failed", message: "no" }, 502);
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { toast } = await import("react-toastify");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { noteEngineChat } = await import("@/features/local-engine/chats");
const { chatHref } = await import("@/shared/ui/agent/file-mentions");
const { ConversationList } = await import("@/features/agent-panel");
const { HostLoadNotice } = await import("./HostLoadNotice");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].findLast(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};

const text = () => document.body.textContent!;

/** Mount a node with a new engine answer book, run `body`, and unmount it. */
async function mounted(node: React.ReactNode, body: () => Promise<void>) {
  calls.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(<LocaleProvider initialLocale="en">{node}</LocaleProvider>),
    );
    await settle();
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}


const SINCE = Date.UTC(2026, 0, 2);
const LOAD = {
  problems: [{ kind: "memory", since: SINCE }],
  diskFreeBytes: null,
  agentsMemoryBytes: 6 * 1024 ** 3,
  rankedBy: "memory",
  agents: [
    { chatId: "c1", agent: "Codex", memoryBytes: 4 * 1024 ** 3, cpuCores: 1 },
    { chatId: null, agent: "OpenCode", memoryBytes: 2 * 1024 ** 3, cpuCores: null },
  ],
  heavyChats: ["c1"],
};
const noop = () => {};
const row = { id: "c1", title: "Tune the prompt", pinned: false, updatedAt: new Date().toISOString() };
const pushed: string[] = [];
const app = (
  <AppRouterContext value={{ push: (href: string) => pushed.push(href), prefetch: noop } as never}>
    <HostLoadNotice />
    <ConversationList
      conversations={[row, { ...row, id: "c2", title: "Other" }] as never}
      loading={false}
      activeId={null}
      unreadIds={new Set()}
      busyIds={new Set()}
      onPick={noop}
      onRename={noop}
      onToggleRead={noop}
      onFork={noop}
      onTogglePin={noop}
      onRegenerateTitle={noop}
      onArchive={noop}
      onDelete={noop}
    />
  </AppRouterContext>
);
const THERE = "link:studio:t1";
const STUDIO = {
  environmentId: "studio",
  name: "Studio",
  titles: { [THERE]: "Train the model" },
  load: {
    ...LOAD,
    problems: [{ kind: "cpu", since: SINCE }],
    rankedBy: "cpu",
    agents: [{ chatId: THERE, agent: "Codex", memoryBytes: 1024 ** 3, cpuCores: 6 }],
    heavyChats: [THERE],
  },
};
const OVERLOADED = () => msg("host_load.there", { name: "Studio", problem: msg("host_load.cpu_there") });
const MEMORY = () => msg("localUsage.host.memory");

void test("a computer without a problem shows no notice", async () => {
  engine = { "keepAwake/load": () => null };
  await mounted(app, async () => {
    assert.ok(calls.some(({ call }) => call === "keepAwake/load"));
    assert.equal(button(MEMORY()), undefined);
    assert.equal(document.querySelectorAll('li [role="img"]').length, 0);
  });
});

void test("the notice explains the problem, marks the chat, and closes its agent", async () => {
  engine = {
    "keepAwake/load": () => LOAD,
    "handoff/linked": () => true,
    "turns/forceStop": () => ({ outcome: "releasing", sharedWith: 0 }),
  };
  noteEngineChat({ id: "c1", title: "Tune the prompt" } as never);
  await mounted(app, async () => {
    const marks = [...document.querySelectorAll('li [role="img"]')].map((mark) => mark.getAttribute("aria-label"));
    assert.deepEqual(marks, [msg("host_load.chat_memory", { used: "4 GB" })]);
    await click(MEMORY());
    const popover = document.querySelector('[role="dialog"]')!;
    assert.ok(popover.textContent!.includes(msg("localUsage.host.memoryText", { used: "6 GB" })));
    assert.ok(popover.textContent!.includes(msg("host_load.shared", { agent: "OpenCode" })));
    // A process of more chats has no chat to move or to stop.
    const labels = [...popover.querySelectorAll("button")].map((each) => each.textContent);
    assert.equal(labels.filter((label) => label === msg("agent.force_stop.action")).length, 1);
    assert.equal(labels.filter((label) => label === msg("machine_handoff.move")).length, 1);
    await click(msg("agent.force_stop.action"));
    assert.deepEqual(calls.find(({ call }) => call === "turns/forceStop")?.args, ["c1"]);
    await click("Tune the prompt");
    assert.deepEqual(pushed, [chatHref("c1")]);
  });
});

void test("a hidden notice stays hidden, and a new problem shows again", async () => {
  dom.window.localStorage.clear();
  let since = SINCE;
  engine = { "keepAwake/load": () => ({ ...LOAD, problems: [{ kind: "memory", since }] }) };
  await mounted(app, async () => {
    await click(MEMORY());
    await click(msg("localUsage.host.hideClear"));
    assert.equal(button(MEMORY()), undefined);
  });
  await mounted(app, async () => assert.equal(button(MEMORY()), undefined));
  since += 60_000;
  await mounted(app, async () => assert.ok(button(MEMORY())));
});

void test("a problem without a start time cannot hide until it clears", async () => {
  dom.window.localStorage.clear();
  engine = { "keepAwake/load": () => ({ ...LOAD, problems: [{ kind: "cpu", since: null }], rankedBy: "cpu" }) };
  await mounted(app, async () => {
    await click(msg("host_load.cpu"));
    assert.equal(button(msg("localUsage.host.hideClear")), undefined);
    assert.ok(button(msg("localUsage.host.hideHour")));
    assert.ok(text().includes(msg("host_load.cpu_text")));
  });
});

void test("a linked computer with a problem shows by its name, and its agent stops there", async () => {
  dom.window.localStorage.clear();
  engine = {
    "keepAwake/load": () => null,
    "computerLinks/loads": () => [STUDIO],
    "movedChat/forceStop": () => ({ outcome: "killed", sharedWith: 0 }),
  };
  pushed.length = 0;
  await mounted(app, async () => {
    await click(OVERLOADED());
    assert.ok(text().includes(msg("host_load.cpu_text")));
    // A chat of this computer has no mark for it, and the chat there cannot move from here.
    assert.equal(document.querySelectorAll('li [role="img"]').length, 0);
    assert.equal(button(msg("machine_handoff.move")), undefined);
    await click(msg("agent.force_stop.action"));
    assert.deepEqual(calls.find(({ call }) => call === "movedChat/forceStop")?.args, [THERE]);
    assert.ok(!calls.some(({ call }) => call === "turns/forceStop"));
    await click("Train the model");
    await React.act(async () => new Promise((done) => setTimeout(done, 500)));
    assert.deepEqual(pushed, [], "the chat there is no page here");
    const there = [...document.querySelectorAll('[role="dialog"]')].find((dialog) => dialog.textContent?.includes("Studio") && !dialog.querySelector("section"));
    assert.ok(there, "the chat of the linked computer is open");
  });
});

void test("each computer hides its own problem", async () => {
  dom.window.localStorage.clear();
  const memory = { ...STUDIO, load: { ...STUDIO.load, problems: [{ kind: "memory", since: SINCE }] } };
  engine = { "keepAwake/load": () => LOAD, "computerLinks/loads": () => [memory] };
  await mounted(app, async () => {
    await click(MEMORY());
    assert.equal(document.querySelectorAll('[role="dialog"] section').length, 2);
    // The last button is the one of the linked computer.
    await click(msg("localUsage.host.hideClear"));
    assert.equal(document.querySelectorAll('[role="dialog"] section').length, 1);
    assert.ok(button(MEMORY()));
  });
  await mounted(app, async () => {
    await click(MEMORY());
    await click(msg("localUsage.host.hideClear"));
    assert.equal(button(MEMORY()), undefined);
  });
});

void test("linked computers that do not answer hide no problem of this computer", async () => {
  dom.window.localStorage.clear();
  engine = { "keepAwake/load": () => LOAD };
  await mounted(app, async () => assert.ok(button(MEMORY())));
});
