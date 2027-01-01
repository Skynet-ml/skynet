import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test, type TestContext } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

// The real hook and the real list client run here; only the network and the app shell are stubs.
const stubs: Record<string, string> = {
  "@/shared/ui/resource-mode-switch": "export const useResourceMode = () => ({ web: globalThis.pollTestWeb });",
  "@/shared/ui/agent/message-time": "export const parseMessageTime = () => undefined;",
  "@/shared/ui/agent/turn-stats": "export const parseTurnStats = () => undefined;",
  "@/shared/lib/thinking-segments": "export const parseThinkingRows = () => undefined;",
  "@/shared/lib/paired-may": "export const pairedMay = () => true;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: '' }); export const isLocalMode = () => false;",
  "@/features/local-engine": "export class EngineError extends Error {} export const forkEngineChat = 0;",
  "@/features/local-engine/chats":
    "export const isKnownEngineChat = () => false;" +
    ["copyReadMarks", "deleteEngineChat", "engineChatResumed", "engineSummary", "followEngineChats", "holdEngineChatMark", "knownEngineChat", "knownEngineChats", "linkEngineChats", "mergeEngineChats", "noteEngineChat", "patchEngineChat", "regenerateEngineTitle", "planRewind", "readEngineChat", "runRewind", "searchEngineChats", "setEngineChatUnread", "turnAfter"]
      .map((name) => `export const ${name} = 0;`)
      .join(""),
  "./engine-history": "export const engineRows = 0;",
  "./engine-media": "export const engineMedia = 0;",
  "@/shared/lib/messages": "export const msg = (key) => key;",
  "@/shared/lib/api":
    "export const apiUrl = (p, s) => (s === 'hosted' ? '/hosted' + p : p);" +
    "export const fetchWithAuthRetry = (...a) => globalThis.pollTestFetch(...a);" +
    "export const hostedRunsAvailable = () => true; export const webPicked = () => globalThis.pollTestWeb;",
  "@/shared/lib/api-route":
    "export const sourceKey = (s, id) => (s === 'hosted' ? 'hosted:' + id : id);" +
    "export const parseSourceKey = (k) => ({ source: 'local', id: k });",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    if (specifier.startsWith("@/")) {
      return nextResolve(new URL(`../../../${specifier.slice(2)}.ts`, import.meta.url).href, context);
    }
    if (/^\.\.?\//.test(specifier) && !specifier.endsWith(".ts") && !context.parentURL?.includes("/node_modules/")) {
      return nextResolve(`${specifier}.ts`, context);
    }
    return nextResolve(specifier, context);
  },
});

const { useConversationStore } = await import("./use-conversation-store.ts");
const { listConversations } = await import("../lib/conversation-api.ts");
const { createRoot } = await import("react-dom/client");

type Store = ReturnType<typeof useConversationStore>;

const row = (id: string, last_seen_at: string | null = "2026-01-03T00:00:00Z") => ({
  id,
  title: id,
  pinned: false,
  archived_at: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  last_seen_at,
});

/** The path and the search of a list request. */
function listPath(url: string): string {
  const { pathname, searchParams } = new URL(url, "http://api.test");
  const q = searchParams.get("q");
  return q ? `${pathname}?q=${q}` : pathname;
}

/** A page with the sidebar's store; `show` sets which stores are mounted. */
async function openPage(t: TestContext) {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  t.mock.timers.enable({ apis: ["setInterval", "setTimeout"] });
  for (const name of ["setInterval", "clearInterval", "setTimeout", "clearTimeout"] as const)
    dom.window[name] = globalThis[name] as never;
  // A browser runs microtasks between two listeners of its own events; jsdom's dispatchEvent does not.
  const onVisibility = new Set<() => void>();
  const page = dom.window.document;
  page.addEventListener = ((type: string, listener: () => void) => {
    if (type === "visibilitychange") onVisibility.add(listener);
    else dom.window.EventTarget.prototype.addEventListener.call(page, type, listener);
  }) as never;
  page.removeEventListener = ((type: string, listener: () => void) => {
    if (type === "visibilitychange") onVisibility.delete(listener);
    else dom.window.EventTarget.prototype.removeEventListener.call(page, type, listener);
  }) as never;

  const asked: string[] = [];
  const server = { answer: async (): Promise<unknown[]> => [row("a")] };
  Object.assign(globalThis, {
    pollTestWeb: false,
    pollTestFetch: async (url: string, init: { method: string }) => {
      if (init.method === "GET") asked.push(listPath(url));
      const body = init.method === "GET" ? await server.answer() : {};
      return { ok: true, status: 200, json: async () => body };
    },
  });
  const stores: Record<string, Store> = {};
  function Probe({ name }: { name: string }) {
    stores[name] = useConversationStore({ enabled: true, poll: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (...names: string[]) =>
    React.act(async () => root.render(names.map((name) => React.createElement(Probe, { key: name, name }))));
  t.after(() => React.act(async () => root.unmount()));
  /** Return the list requests sent while `work` runs. */
  const during = async (work: () => unknown) => {
    asked.length = 0;
    await React.act(async () => void (await work()));
    return [...asked];
  };
  const wait = (seconds: number) =>
    during(async () => {
      for (let i = 0; i < seconds; i++) {
        t.mock.timers.tick(1_000);
        await Promise.resolve();
      }
    });
  const look = (visibilityState: "hidden" | "visible") =>
    during(async () => {
      Object.defineProperty(document, "visibilityState", { value: visibilityState, configurable: true });
      for (const listener of [...onVisibility]) {
        listener();
        for (let i = 0; i < 10; i++) await Promise.resolve();
      }
    });
  await show("sidebar");
  return { stores, server, show, during, wait, look };
}

const LIST = "/agent/conversations";

test("the sidebar and the panel share one list request on each tick, also when one opens later", async (t) => {
  const { stores, show, during, wait, look } = await openPage(t);
  await wait(5);
  await show("sidebar", "panel");
  assert.deepEqual(await wait(60), Array(4).fill(LIST));
  assert.deepEqual(stores.panel!.conversations.map((r) => r.id), ["a"]);
  assert.deepEqual(stores.sidebar!.conversations.map((r) => r.id), ["a"]);

  // The end of a turn, and the return to the tab.
  assert.deepEqual(await during(() => stores.panel!.resync()), [LIST]);
  assert.deepEqual(await look("hidden"), []);
  assert.deepEqual(await wait(60), []);
  assert.deepEqual(await look("visible"), [LIST]);

  // One store goes: the other one polls on. No store: no poll.
  await show("panel");
  assert.deepEqual(await wait(60), Array(4).fill(LIST));
  await show();
  assert.deepEqual(await wait(60), []);
  assert.deepEqual(await look("visible"), []);
});

test("a store with a search does not share its request", async (t) => {
  const { stores, show, during, wait } = await openPage(t);
  await show("sidebar", "panel");
  assert.deepEqual(await during(() => stores.panel!.refresh({ q: "find" })), [`${LIST}?q=find`]);
  assert.deepEqual((await wait(15)).sort(), [LIST, `${LIST}?q=find`]);
});

test("a list read after an unread mark is saved does not join a request sent before it", async (t) => {
  const { stores, server, show, during } = await openPage(t);
  await show("sidebar", "panel");
  const answers: Array<(rows: unknown[]) => void> = [];
  server.answer = () => new Promise((resolve) => answers.push(resolve));

  assert.equal((await during(() => void stores.sidebar!.refresh())).length, 1);
  await during(() => stores.panel!.markUnread("a"));
  assert.equal((await during(() => void stores.panel!.refresh())).length, 1);
  assert.equal(answers.length, 2);

  // The old answer still says read; only the new one holds the saved mark.
  await during(() => answers[0]!([row("a")]));
  assert.equal(stores.sidebar!.unreadIds.has("a"), true);
  assert.equal(stores.panel!.unreadIds.has("a"), true);
  await during(() => answers[1]!([row("a", null)]));
  assert.equal(stores.panel!.unreadIds.has("a"), true);
});

test("the Local and Web lists, and a read that can be aborted, never share a request", async (t) => {
  const { during } = await openPage(t);
  let lists: Array<Array<{ id: string }> | null> = [];
  const asked = await during(async () => {
    const local = listConversations();
    Object.assign(globalThis, { pollTestWeb: true });
    const web = listConversations();
    Object.assign(globalThis, { pollTestWeb: false });
    lists = await Promise.all([local, web, listConversations(undefined, new AbortController().signal)]);
  });
  assert.deepEqual(asked.sort(), [LIST, LIST, `/hosted${LIST}`]);
  assert.deepEqual(lists.map((rows) => rows?.[0]?.id), ["a", "hosted:a", "a"]);
});
