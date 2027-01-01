import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const stubs: Record<string, string> = {
  "../lib/conversation-api":
    "export const listConversations = (...a) => globalThis.storeTestList(...a);" +
    "export const deleteConversation = async (...a) => globalThis.storeTestDelete ? globalThis.storeTestDelete(...a) : true;" +
    "export const getConversation = (...a) => globalThis.storeTestGet(...a);" +
    "export const patchConversation = (...a) => globalThis.storeTestPatch ? globalThis.storeTestPatch(...a) : Promise.resolve(null);" +
    "export const regenerateConversationTitle = async () => null;" +
    "export const setConversationArchived = async () => undefined;" +
    "export const markConversationSeen = async (id) => { (globalThis.storeTestSeen ??= []).push(id); return true; };" +
    "export const markConversationUnseen = async (...a) => globalThis.storeTestUnseen ? globalThis.storeTestUnseen(...a) : true;",
  "@/shared/ui/resource-mode-switch": "export const useResourceMode = () => ({ web: globalThis.storeTestWeb });",
  "@/shared/lib/messages": "export const msg = (key) => key;",
  "react-toastify": "export const toast = { error: (text) => (globalThis.storeTestToasts ??= []).push(text) };",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/hooks/use-source-swap") {
      return { shortCircuit: true, url: new URL("../../../shared/hooks/use-source-swap.ts", import.meta.url).href };
    }
    if (specifier === "@/shared/lib/list-edits") {
      return { shortCircuit: true, url: new URL("../../../shared/lib/list-edits.ts", import.meta.url).href };
    }
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    return nextResolve(specifier, context);
  },
});

const { useConversationStore } = await import("./use-conversation-store.ts");
const { useFollowStartSteps, useOneReadAtATime, useReloadOnServerTurn } = await import("./use-seen-on-leave.ts");
const { createRoot } = await import("react-dom/client");

test("a chat list reply from the side the user left does not replace the current side's list", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const pending: Array<(rows: Array<{ id: string }>) => void> = [];
  Object.assign(globalThis, {
    storeTestWeb: false,
    storeTestList: () => new Promise((resolve) => pending.push(resolve)),
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe({ web }: { web: boolean }) {
    (globalThis as { storeTestWeb?: boolean }).storeTestWeb = web;
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () => root.render(React.createElement(Probe, { web: false })));
    await React.act(async () => root.render(React.createElement(Probe, { web: true })));
    assert.equal(pending.length, 2);

    await React.act(async () => pending[1]!([{ id: "web-chat" }]));
    await React.act(async () => pending[0]!([{ id: "local-chat" }]));
    assert.deepEqual(current!.conversations.map((row) => row.id), ["web-chat"]);
    assert.equal(current!.loading, false);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("a failed list read says so and keeps the rows; the next good read clears it", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  let answer: Array<{ id: string }> | null = null;
  Object.assign(globalThis, { storeTestWeb: true, storeTestList: async () => answer });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    assert.equal(current!.loadFailed, true);
    answer = [{ id: "c1" }];
    await React.act(async () => current!.refresh());
    assert.equal(current!.loadFailed, false);
    answer = null;
    await React.act(async () => current!.refresh());
    assert.equal(current!.loadFailed, true);
    assert.deepEqual(current!.conversations.map((row) => row.id), ["c1"]);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("a model title renames only a listed row that still shows the cut title", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const row = (id: string, title: string) => ({
    id,
    title,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    preview: null,
  });
  let finishPatch: (value: ReturnType<typeof row>) => void = () => {};
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => [row("kept", "cut a"), row("renamed", "cut b"), row("gone", "cut c")],
    storeTestPatch: () => new Promise((resolve) => (finishPatch = resolve)),
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const titles = () => Object.fromEntries(current!.conversations.map((r) => [r.id, r.title]));
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    let renaming: Promise<void> = Promise.resolve();
    await React.act(async () => {
      renaming = current!.rename("renamed", "Mine");
    });
    await React.act(async () => current!.remove("gone"));
    await React.act(async () => {
      current!.applyTitle("kept", "Model a", "cut a");
      current!.applyTitle("renamed", "Model b", "cut b");
      current!.applyTitle("gone", "Model c", "cut c");
      current!.applyTitle("never-listed", "Model d", "cut d");
    });
    assert.deepEqual(titles(), { kept: "Model a", renamed: "Mine" });

    await React.act(async () => {
      finishPatch(row("renamed", "Mine"));
      await renaming;
    });
    assert.equal(titles().renamed, "Mine");
  } finally {
    delete (globalThis as { storeTestPatch?: unknown }).storeTestPatch;
    await React.act(async () => root.unmount());
  }
});

test("a later meta event does not put the cut title back, and a missed title is read again", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const row = (id: string, title: string) => ({
    id,
    title,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    preview: null,
  });
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => [row("a", "cut a"), row("b", "cut b")],
    storeTestGet: async (id: string) => (id === "b" ? row("b", "Saved b") : null),
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const titles = () => Object.fromEntries(current!.conversations.map((r) => [r.id, r.title]));
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    // Both in one batch: the meta event must see the title that applyTitle queued.
    await React.act(async () => {
      current!.applyTitle("a", "Model a", "cut a");
      current!.upsertFromMeta("a", "cut a");
    });
    assert.equal(titles().a, "Model a");
    await React.act(async () => current!.upsertFromMeta("a", "cut a"));
    assert.equal(titles().a, "Model a");
    // A list reply that left before the title save still holds the cut title.
    await React.act(async () => current!.refresh());
    assert.equal(titles().a, "Model a");
    assert.equal(titles().b, "cut b");
    await React.act(async () => current!.upsertFromMeta("a", "Other"));
    assert.equal(titles().a, "Other");

    let found: boolean | undefined;
    await React.act(async () => void (found = await current!.reloadTitle("a", "Model a")));
    assert.equal(found, false);
    await React.act(async () => void (found = await current!.reloadTitle("b", "cut b")));
    assert.equal(found, true);
    assert.equal(titles().b, "Saved b");
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("a rename back to the cut title shows, after a rename here or a list with the model title", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const row = (id: string, title: string) => ({
    id,
    title,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    preview: null,
  });
  let listed = [row("a", "cut a"), row("b", "cut b")];
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => listed,
    storeTestPatch: async (id: string, patch: { title: string }) => row(id, patch.title),
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const titles = () => Object.fromEntries(current!.conversations.map((r) => [r.id, r.title]));
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    await React.act(async () => {
      current!.applyTitle("a", "Model a", "cut a");
      current!.applyTitle("b", "Model b", "cut b");
    });
    // "a": the server row shows the model title, then another tab renames it to the cut text.
    // "b" is still listed with its cut title: an older list reply.
    listed = [row("a", "Model a"), row("b", "cut b")];
    await React.act(async () => current!.refresh());
    // "b": a rename in this tab, then another tab renames it to the cut text.
    await React.act(async () => current!.rename("b", "Mine"));
    listed = [row("a", "cut a"), row("b", "cut b")];
    await React.act(async () => current!.refresh());
    assert.deepEqual(titles(), { a: "cut a", b: "cut b" });
  } finally {
    delete (globalThis as { storeTestPatch?: unknown }).storeTestPatch;
    await React.act(async () => root.unmount());
  }
});

test("a failed rename shows the saved title, not the stale cut title, and keeps the cut-title guard", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const row = (id: string, title: string) => ({
    id,
    title,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    preview: null,
  });
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => [row("a", "cut a"), row("b", "cut b")],
    storeTestPatch: async () => null,
    storeTestGet: async (id: string) => (id === "a" ? row("a", "Model a") : null),
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const titles = () => Object.fromEntries(current!.conversations.map((r) => [r.id, r.title]));
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    // "a": the server saved the model title while the failed rename was in flight.
    await React.act(async () => current!.rename("a", "Mine"));
    assert.equal(titles().a, "Model a");
    // "b": the model title came first; the read after the failed rename also fails.
    await React.act(async () => current!.applyTitle("b", "Model b", "cut b"));
    await React.act(async () => current!.rename("b", "Mine"));
    assert.equal(titles().b, "Model b");
    await React.act(async () => current!.upsertFromMeta("b", "cut b"));
    assert.equal(titles().b, "Model b");
  } finally {
    delete (globalThis as { storeTestPatch?: unknown }).storeTestPatch;
    await React.act(async () => root.unmount());
  }
});

test("two stores share one seen map, so a chat one store marks seen is not lost by the other", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const row = (id: string) => ({
    id,
    title: id,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    preview: null,
  });
  Object.assign(globalThis, { storeTestWeb: true, storeTestList: async () => [row("x"), row("y")], storeTestSeen: [] });
  const stores: Record<string, ReturnType<typeof useConversationStore>> = {};
  function Probe({ name }: { name: string }) {
    stores[name] = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () =>
      root.render([
        React.createElement(Probe, { key: "a", name: "a" }),
        React.createElement(Probe, { key: "b", name: "b" }),
      ]),
    );
    assert.deepEqual([...stores.a!.unreadIds].sort(), ["x", "y"]);
    await React.act(async () => stores.a!.markSeen("x"));
    await React.act(async () => stores.b!.markSeen("y"));
    assert.deepEqual((globalThis as { storeTestSeen?: string[] }).storeTestSeen, ["x", "y"]);
    assert.equal(stores.a!.unreadIds.size, 0);
    assert.equal(stores.b!.unreadIds.size, 0);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("a change another store announces keeps this store's search, and an older list reply loses", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const row = (id: string) => ({
    id,
    title: id,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    preview: null,
  });
  const asked: Array<{ q?: string } | undefined> = [];
  const pending: Array<(rows: ReturnType<typeof row>[]) => void> = [];
  let hold = false;
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: (params?: { q?: string }) => {
      asked.push(params);
      if (hold) return new Promise((resolve) => pending.push(resolve));
      return Promise.resolve(params?.q ? [row(`match-${params.q}`)] : [row("x"), row("y")]);
    },
    storeTestPatch: async (id: string) => ({ ...row(id), pinned: true }),
  });
  const stores: Record<string, ReturnType<typeof useConversationStore>> = {};
  function Probe({ name }: { name: string }) {
    stores[name] = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const ids = (name: string) => stores[name]!.conversations.map((r) => r.id);
  try {
    await React.act(async () =>
      root.render([
        React.createElement(Probe, { key: "a", name: "a" }),
        React.createElement(Probe, { key: "b", name: "b" }),
      ]),
    );
    await React.act(async () => stores.a!.refresh({ q: "find" }));
    assert.deepEqual(ids("a"), ["match-find"]);
    asked.length = 0;
    await React.act(async () => stores.b!.togglePin("x", true));
    assert.deepEqual(asked, [{ q: "find", previews: false }]);
    assert.deepEqual(ids("a"), ["match-find"]);

    hold = true;
    await React.act(async () => {
      void stores.a!.refresh({ q: "old" });
      void stores.a!.refresh({ q: "new" });
    });
    await React.act(async () => pending[1]!([row("match-new")]));
    await React.act(async () => pending[0]!([row("match-old")]));
    assert.deepEqual(ids("a"), ["match-new"]);
    assert.equal(stores.a!.loading, false);
  } finally {
    delete (globalThis as { storeTestPatch?: unknown }).storeTestPatch;
    await React.act(async () => root.unmount());
  }
});

test("a resync after a saved reply reads every store's list again, so the sidebar shows the chat unread", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  dom.window.localStorage.clear();
  let updatedAt = "2026-01-01T00:00:00Z";
  const asked: string[] = [];
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => {
      asked.push("list");
      return [
        { id: "b", title: "b", pinned: false, archivedAt: null, createdAt: updatedAt, updatedAt, preview: null },
      ];
    },
  });
  const stores: Record<string, ReturnType<typeof useConversationStore>> = {};
  function Probe({ name }: { name: string }) {
    stores[name] = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () =>
      root.render([
        React.createElement(Probe, { key: "panel", name: "panel" }),
        React.createElement(Probe, { key: "sidebar", name: "sidebar" }),
      ]),
    );
    await React.act(async () => stores.panel!.markSeen("b"));
    assert.equal(stores.sidebar!.unreadIds.has("b"), false);

    // The server saves the reply after the user left the chat.
    updatedAt = new Date(Date.now() + 60_000).toISOString();
    asked.length = 0;
    await React.act(async () => stores.panel!.resync());
    assert.equal(asked.length, 2);
    assert.equal(stores.sidebar!.unreadIds.has("b"), true);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("the server's read time and activity drive unread and the live marks", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  dom.window.localStorage.setItem("app.agent.conversations.lastSeen", "{}");
  const row = (id: string, lastSeenAt: string | null, activity: string) => ({
    id,
    title: id,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-02T00:00:00Z",
    preview: null,
    lastSeenAt,
    activity,
  });
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => [
      row("s-read", "2026-01-02T00:00:00Z", "working"),
      row("s-new", "2026-01-01T00:00:00Z", "waiting"),
      row("s-never", null, "idle"),
    ],
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    assert.deepEqual([...current!.unreadIds].sort(), ["s-never", "s-new"]);
    assert.deepEqual([...current!.serverActivity.busy], ["s-read"]);
    assert.deepEqual([...current!.serverActivity.waiting], ["s-new"]);
    assert.equal(window.localStorage.getItem("app.agent.conversations.lastSeen"), null);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("a polling store reads the list again when the tab comes back into view", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  let asked = 0;
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => {
      asked++;
      return [];
    },
  });
  function Probe({ poll }: { poll: boolean }) {
    useConversationStore({ enabled: true, poll });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () => root.render(React.createElement(Probe, { poll: false })));
    await React.act(async () => document.dispatchEvent(new dom.window.Event("visibilitychange")));
    assert.equal(asked, 1);
    await React.act(async () => root.render(React.createElement(Probe, { poll: true })));
    await React.act(async () => document.dispatchEvent(new dom.window.Event("visibilitychange")));
    assert.equal(asked, 2);
  } finally {
    await React.act(async () => root.unmount());
  }
});

/** Mount one store on a fresh page and return a reader of its state. */
async function mountStore() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
    storeTestWeb: true,
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  return { store: () => current!, unmount: () => React.act(async () => root.unmount()) };
}

const listRow = (id: string, lastSeenAt: string | null = null) => ({
  id,
  title: id,
  pinned: false,
  archivedAt: null,
  createdAt: "2026-01-01T00:00:00Z",
  updatedAt: "2026-01-02T00:00:00Z",
  preview: null,
  lastSeenAt,
  activity: "idle",
});

test("a chat marked unread here shows read after another device reads it, not before", async () => {
  // The other device read the chat long ago by this device's clock.
  const readElsewhere = "2026-01-04T00:00:00Z";
  let lastSeenAt: string | null = "2026-01-03T00:00:00Z";
  let endSave = (_ok: boolean) => {};
  Object.assign(globalThis, {
    storeTestList: async () => [listRow("m-1", lastSeenAt)],
    storeTestUnseen: () => new Promise((resolve) => (endSave = resolve)),
  });
  const { store, unmount } = await mountStore();
  try {
    assert.equal(store().unreadIds.has("m-1"), false);
    await React.act(async () => store().markUnread("m-1"));
    // The save is not done, so the list still carries the old read time.
    await React.act(async () => store().refresh());
    assert.equal(store().unreadIds.has("m-1"), true);
    lastSeenAt = null;
    await React.act(async () => endSave(true));
    await React.act(async () => store().refresh());
    assert.equal(store().unreadIds.has("m-1"), true);
    lastSeenAt = readElsewhere;
    await React.act(async () => store().refresh());
    assert.equal(store().unreadIds.has("m-1"), false);
    // A second mark is a new one.
    await React.act(async () => store().markUnread("m-1"));
    assert.equal(store().unreadIds.has("m-1"), true);
    // A mark the server refuses goes back to read.
    await React.act(async () => endSave(false));
    assert.equal(store().unreadIds.has("m-1"), false);
  } finally {
    await unmount();
    Object.assign(globalThis, { storeTestUnseen: undefined });
  }
});

test("seen and unread writes of one chat reach the server in the user's order", async () => {
  const order: string[] = [];
  let endUnseen = () => {};
  Object.assign(globalThis, {
    storeTestList: async () => [listRow("o-1", "2026-01-03T00:00:00Z")],
    storeTestSeen: { push: (id: string) => order.push(`seen ${id}`) },
    storeTestUnseen: (id: string) =>
      new Promise((resolve) => {
        endUnseen = () => {
          order.push(`unseen ${id}`);
          resolve(true);
        };
      }),
  });
  const { store, unmount } = await mountStore();
  try {
    await React.act(async () => store().markUnread("o-1"));
    await React.act(async () => store().markSeen("o-1"));
    assert.deepEqual(order, []);
    await React.act(async () => endUnseen());
    assert.deepEqual(order, ["unseen o-1", "seen o-1"]);
    assert.equal(store().unreadIds.has("o-1"), false);
  } finally {
    await unmount();
    Object.assign(globalThis, { storeTestUnseen: undefined, storeTestSeen: undefined });
  }
});

test("a row goes only when the server confirms its delete, and a failed delete keeps it", async () => {
  const ends = new Map<string, (ok: boolean) => void>();
  Object.assign(globalThis, {
    storeTestList: async () => ["d-1", "d-2", "d-3"].map((id) => listRow(id)),
    storeTestDelete: (id: string) => new Promise((resolve) => ends.set(id, resolve)),
  });
  const { store, unmount } = await mountStore();
  try {
    // One render's store runs both deletes, as "Delete all chats" does.
    const { remove } = store();
    await React.act(async () => {
      void remove("d-1");
      void remove("d-2");
    });
    assert.deepEqual(
      store().conversations.map((row) => row.id),
      ["d-1", "d-2", "d-3"],
    );
    // The list read after d-1's delete is still open when d-2's delete fails.
    Object.assign(globalThis, { storeTestList: () => new Promise(() => {}) });
    await React.act(async () => ends.get("d-1")!(true));
    await React.act(async () => ends.get("d-2")!(false));
    assert.deepEqual(
      store().conversations.map((row) => row.id),
      ["d-2", "d-3"],
    );
  } finally {
    await unmount();
    Object.assign(globalThis, { storeTestDelete: undefined });
  }
});

test("a failed pin or repository change puts back only that value", async () => {
  Object.assign(globalThis, {
    storeTestList: async () => [listRow("p-1"), listRow("p-2")],
    storeTestPatch: undefined,
  });
  const { store, unmount } = await mountStore();
  try {
    const { togglePin, setWorkspace, remove } = store();
    await React.act(async () => {
      await Promise.all([
        remove("p-2"),
        togglePin("p-1", true),
        setWorkspace("p-1", { repoProvider: "github", repository: "acme/widgets", repoPath: null }),
      ]);
    });
    assert.deepEqual(
      store().conversations.map((row) => [row.id, row.pinned, row.workspace ?? null]),
      [["p-1", false, null]],
    );
  } finally {
    await unmount();
  }
});

test("a turn's row takes the server's time, and stays read, when the browser's clock is wrong", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true });
  Object.assign(globalThis, { storeTestWeb: true, storeTestList: async () => [] });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    // One server is behind the browser, the other one ahead of it.
    for (const at of ["2020-01-01T00:00:00+00:00", "2099-01-01T00:00:00+00:00"]) {
      await React.act(async () => current!.upsertFromMeta("clock", "t", at));
      assert.equal(current!.conversations.find((r) => r.id === "clock")?.updatedAt, at);
      assert.equal(current!.unreadIds.has("clock"), false);
    }
  } finally {
    await React.act(async () => root.unmount());
  }
});

for (const saved of [true, false]) {
  test(`a chat's environment change is ${saved ? "kept" : "put back when the save fails"} (SKY-1406)`, async () => {
    const patches: unknown[] = [];
    Object.assign(globalThis, {
      storeTestList: async () => [{ ...listRow("e-1"), environmentId: "env-old" }],
      storeTestPatch: async (id: string, patch: unknown) => {
        patches.push([id, patch]);
        return saved ? { ...listRow(id), environmentId: null } : null;
      },
    });
    const { store, unmount } = await mountStore();
    try {
      let ok: boolean | undefined;
      await React.act(async () => {
        ok = await store().setEnvironment("e-1", null);
      });
      assert.equal(ok, saved);
      assert.deepEqual(patches, [["e-1", { environment_id: null }]]);
      assert.equal(store().conversations[0]?.environmentId, saved ? null : "env-old");
    } finally {
      await unmount();
      delete (globalThis as { storeTestPatch?: unknown }).storeTestPatch;
    }
  });
}

test("a change of the added repositories does not send the chat's own one, and the reverse (SKY-1409)", async () => {
  const own = { provider: "github" as const, repository: "acme/shop", path: null, branch: "dev" };
  const extras = [{ repository: "acme/site", branch: null }];
  const patches: unknown[] = [];
  Object.assign(globalThis, {
    storeTestList: async () => [{ ...listRow("x-1"), workspace: own }],
    storeTestPatch: async (id: string, patch: { workspace?: unknown }) => {
      patches.push(patch);
      return { ...listRow(id), workspace: patch.workspace ?? { ...own, extras } };
    },
  });
  const { store, unmount } = await mountStore();
  try {
    await React.act(async () => {
      await store().setWorkspace("x-1", { ...own, extras });
    });
    assert.deepEqual(store().conversations[0]?.workspace?.extras, extras);
    await React.act(async () => {
      await store().setWorkspace("x-1", { ...own, branch: "main", extras });
    });
    // A chat that the list does not hold yet needs both parts.
    await React.act(async () => {
      await store().setWorkspace("x-2", { ...own, extras });
    });
    const raw = [{ repository: "acme/site", repo_branch: null }];
    assert.deepEqual(patches, [
      { extra_repositories: raw },
      { workspace: { ...own, branch: "main", extras } },
      { workspace: { ...own, extras }, extra_repositories: raw },
    ]);
  } finally {
    await unmount();
    delete (globalThis as { storeTestPatch?: unknown }).storeTestPatch;
  }
});

test("a hidden tab reads no chat, and shows the sandbox start of the turn when it shows again (SKY-1406)", async (t) => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  t.mock.timers.enable({ apis: ["setInterval", "setTimeout"] });
  for (const name of ["setInterval", "clearInterval", "setTimeout", "clearTimeout"] as const)
    dom.window[name] = globalThis[name] as never;
  const server = { activity: "idle", startMark: null as string | null };
  const count = { lists: 0, reads: 0 };
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestList: async () => (count.lists++, [{ ...listRow("a"), ...server }]),
  });
  let shown: string | null = null;
  const reload = async () => {
    count.reads++;
    shown = server.startMark;
    return true;
  };
  function Probe() {
    const { conversations, serverActivity } = useConversationStore({ enabled: true, poll: true });
    const readOnce = useOneReadAtATime(reload);
    useReloadOnServerTurn("a", false, serverActivity.busy, conversations, null, readOnce);
    useFollowStartSteps("a", false, conversations, readOnce);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  t.after(() => React.act(async () => root.unmount()));
  const run = async (seconds: number) => {
    count.lists = count.reads = 0;
    for (let i = 0; i < seconds; i++) await React.act(async () => t.mock.timers.tick(1_000));
    return { ...count };
  };
  const look = (visibilityState: "hidden" | "visible") =>
    React.act(async () => {
      Object.defineProperty(document, "visibilityState", { value: visibilityState, configurable: true });
      document.dispatchEvent(new dom.window.Event("visibilitychange"));
    });
  await React.act(async () => root.render(React.createElement(Probe)));
  await run(1);

  // A visible tab with a turn that starts no sandbox: only the read of its start.
  server.activity = "working";
  assert.equal((await run(15)).reads, 1);
  assert.deepEqual(await run(600), { lists: 40, reads: 0 });
  server.startMark = "7:active";
  assert.equal((await run(15)).reads, 1);
  assert.equal(shown, "7:active");

  await look("hidden");
  server.startMark = "7:done";
  assert.deepEqual(await run(3_600), { lists: 0, reads: 0 });
  await look("visible");
  assert.equal(count.reads, 1);
  assert.equal(shown, "7:done");

  // The turn ends, and a new one starts another sandbox, while the tab is hidden.
  await look("hidden");
  server.startMark = "9:done";
  assert.deepEqual(await run(3_600), { lists: 0, reads: 0 });
  await look("visible");
  assert.equal(shown, "9:done");

  await look("hidden");
  Object.assign(server, { activity: "idle", startMark: null });
  assert.deepEqual(await run(3_600), { lists: 0, reads: 0 });
  await look("visible");
  assert.equal(count.reads, 1);
  assert.deepEqual(await run(600), { lists: 40, reads: 0 });
});

test("a failed pin, rename or unread mark goes back alone and says what failed", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const row = (id: string, over: object = {}) => ({
    id,
    title: `Title ${id}`,
    pinned: false,
    archivedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    lastSeenAt: "2026-01-02T00:00:00Z",
    preview: null,
    ...over,
  });
  const patches: Array<(value: unknown) => void> = [];
  const lists: Array<(rows: unknown[]) => void> = [];
  let unseen: (ok: boolean) => void = () => {};
  const toasts: string[] = [];
  Object.assign(globalThis, {
    storeTestWeb: true,
    storeTestToasts: toasts,
    storeTestList: () => new Promise((resolve) => lists.push(resolve)),
    storeTestGet: async () => null,
    storeTestPatch: () => new Promise((resolve) => patches.push(resolve)),
    storeTestUnseen: () => new Promise((resolve) => (unseen = resolve)),
  });
  let current: ReturnType<typeof useConversationStore>;
  function Probe() {
    current = useConversationStore({ enabled: true });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const shown = (id: string) => {
    const found = current!.conversations.find((r) => r.id === id)!;
    return [found.title, found.pinned];
  };
  const act = (work: () => unknown) => React.act(async () => void work());
  try {
    await act(() => root.render(React.createElement(Probe)));
    await act(() => lists[0]!([row("p"), row("q")]));

    // The row changes before any answer, and each failure takes back only its own change.
    await act(() => current!.togglePin("p", true));
    await act(() => current!.rename("p", "Mine"));
    assert.deepEqual(shown("p"), ["Mine", true]);
    await act(() => patches[0]!(null));
    assert.deepEqual(shown("p"), ["Mine", false]);
    assert.deepEqual(toasts, ["sidebar.pin.failed"]);
    await act(() => patches[1]!(null));
    assert.deepEqual(shown("p"), ["Title p", false]);
    assert.deepEqual(toasts, ["sidebar.pin.failed", "sidebar.rename.failed"]);

    await act(() => current!.markUnread("p"));
    assert.ok(current!.unreadIds.has("p"));
    await act(() => unseen(false));
    assert.ok(!current!.unreadIds.has("p"));
    assert.equal(toasts.at(-1), "sidebar.chats.unread_failed");

    // A list read from before the pin answers last: it must not take the pin back.
    await act(() => current!.refresh());
    await act(() => current!.togglePin("q", true));
    await act(() => patches[2]!(row("q", { pinned: true })));
    await act(() => lists[1]!([row("p"), row("q")]));
    assert.deepEqual(shown("q"), ["Title q", true]);
    // A read from after the save is the truth again, also when another tab took the pin off.
    await act(() => current!.refresh());
    await act(() => lists[2]!([row("p"), row("q")]));
    assert.deepEqual(shown("q"), ["Title q", false]);

    await act(() => current!.setWorkspace("p", null));
    await act(() => patches[3]!(null));
    assert.equal(toasts.at(-1), "agent.workspace.save_failed");

    // The read after a failed rename answers after a newer rename and its list read.
    let detail: (value: unknown) => void = () => {};
    Object.assign(globalThis, { storeTestGet: () => new Promise((resolve) => (detail = resolve)) });
    await act(() => current!.rename("p", "One"));
    await act(() => current!.rename("p", "Two"));
    await act(() => patches[4]!(null));
    await act(() => patches[5]!(row("p", { title: "Two" })));
    await act(() => current!.refresh());
    await act(() => lists[3]!([row("p", { title: "Two" }), row("q")]));
    await act(() => detail({ title: "Title p" }));
    assert.deepEqual(shown("p"), ["Two", false]);
    // With no newer title, the read shows the title the server saved during the rename.
    await act(() => current!.rename("q", "One"));
    await act(() => patches[6]!(null));
    await act(() => detail({ title: "Model title" }));
    assert.deepEqual(shown("q"), ["Model title", false]);
  } finally {
    for (const key of ["storeTestPatch", "storeTestUnseen", "storeTestToasts"])
      delete (globalThis as Record<string, unknown>)[key];
    await React.act(async () => root.unmount());
  }
});
