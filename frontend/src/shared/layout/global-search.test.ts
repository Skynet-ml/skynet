import assert from "node:assert/strict";
import { Module } from "node:module";
import path from "node:path";
import { test } from "node:test";
import * as React from "react";
import { renderToStaticMarkup, renderToString } from "react-dom/server";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

(globalThis as { React?: typeof React }).React = React;
const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});

function stub(id: string, exports: Record<string, unknown>) {
  const resolved = jiti.resolve(id);
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module;
}

stub("next/navigation", { useRouter: () => ({ push: () => {} }) });
stub("next-auth/react", { useSession: () => ({ data: null }) });
let search: (query?: { q: string }) => Promise<unknown[] | null> = () => Promise.resolve([]);
stub("@/features/agent-panel", {
  listConversations: (query?: { q: string }) => search(query),
  queueAgentPrompt: () => {},
  useGeneralistPanelStateOptional: () => null,
});
stub("@/features/settings", {
  SETTINGS_TABS: {},
  settingsSearchEntries: () => [],
  useOpenMcpSetup: () => () => {},
  useSettingsModal: () => ({ open: false, setOpen: () => {}, openTo: () => {}, guided: false }),
});
// The real barrel loads react-dom before a test makes its window.
let engineReady = false;
stub("@/features/local-runtime", { useEngineReady: () => engineReady });
stub("@/shared/providers", { useLocale: () => ({ locale: "en" }) });
stub("@/shared/hooks/use-linked-account", {
  useLinkedAccount: () => undefined,
  onLinkChange: () => () => {},
  unlinkHostedAccount: () => Promise.resolve(),
});

// Render the palette contents without the dialog's client-only portal.
const inline = ({ children }: React.PropsWithChildren) =>
  React.createElement(React.Fragment, null, children);
stub("@/shared/ui/primitives/dialog", {
  Dialog: inline,
  DialogContent: inline,
  DialogDescription: inline,
  DialogHeader: inline,
  DialogTitle: inline,
});
// The docs agent is not part of the shortcut label.
stub("@/features/docs/components/docs-agent-panel", { DocsAgentPanel: () => null });

type Row = { id: string; title: string; pinned: boolean; updatedAt: string; preview: string | null };
const { GlobalSearch, mergeChatRows } = await jiti.import<{
  GlobalSearch: React.ComponentType;
  mergeChatRows: (local: Row[], server: Row[]) => Row[];
}>("./global-search");
const { DocsSearch } = await jiti.import<{
  DocsSearch: React.ComponentType<{ locale: string; dir: "ltr"; labels: Record<string, string> }>;
}>("@/features/docs/components/docs-search");
const { TooltipProvider } = await jiti.import<{ TooltipProvider: React.ComponentType }>(
  "@/shared/ui/primitives/tooltip",
);
const { buildActiveCatalog } = await jiti.import<{
  buildActiveCatalog: (locale: string) => Record<string, string>;
}>("@/shared/lib/messages.server");
const { setServerMessages } = await jiti.import<{
  setServerMessages: (messages: Record<string, string>, locale: string) => void;
}>("@/shared/lib/runtime-messages");
const messages = buildActiveCatalog("en");
setServerMessages(messages, "en");
const { APP_PAGES } = await jiti.import<{ APP_PAGES: { id: string; localOnly?: boolean }[] }>("@/shared/lib/app-pages");

void test("Downloads and Storage stay searchable on the web but not in the desktop app", () => {
  const previousMode = process.env.APP_LOCAL_MODE;
  try {
    for (const local of [false, true, false]) {
      process.env.APP_LOCAL_MODE = local ? "1" : "0";
      const html = renderToStaticMarkup(React.createElement(GlobalSearch));
      for (const page of APP_PAGES) {
        assert.equal(
          html.includes(`id="global-search-page-${page.id}"`),
          // The server render has no Local/Web pick, so it shows the Mac's own data.
          // New optimization has no entry: a new optimization starts in a chat.
          // No engine answered, so its pages stay out of the search too.
          page.id !== "submit" &&
            !page.localOnly &&
            !(local && (page.id === "download" || page.id === "storage")),
          `${local}: ${page.id}`,
        );
      }
    }
  } finally {
    if (previousMode === undefined) delete process.env.APP_LOCAL_MODE;
    else process.env.APP_LOCAL_MODE = previousMode;
  }
});

void test("Issues is in the search only in the desktop app with its engine on", () => {
  const previousMode = process.env.APP_LOCAL_MODE;
  try {
    for (const [local, ready] of [
      [false, true],
      [true, false],
      [true, true],
    ] as const) {
      process.env.APP_LOCAL_MODE = local ? "1" : "0";
      engineReady = ready;
      const html = renderToStaticMarkup(React.createElement(GlobalSearch));
      assert.equal(html.includes('id="global-search-page-issues"'), local && ready);
    }
  } finally {
    engineReady = false;
    if (previousMode === undefined) delete process.env.APP_LOCAL_MODE;
    else process.env.APP_LOCAL_MODE = previousMode;
  }
});

void test("the help actions are in the search only in the desktop app", () => {
  const previousMode = process.env.APP_LOCAL_MODE;
  try {
    for (const local of [false, true]) {
      process.env.APP_LOCAL_MODE = local ? "1" : "0";
      const html = renderToStaticMarkup(React.createElement(GlobalSearch));
      assert.equal(html.includes('id="global-search-action-help-feedback"'), local);
      // The stubbed shell has no agent panel, so no chat can start.
      assert.equal(html.includes('id="global-search-action-help-agent"'), false);
    }
  } finally {
    if (previousMode === undefined) delete process.env.APP_LOCAL_MODE;
    else process.env.APP_LOCAL_MODE = previousMode;
  }
});

void test("mergeChatRows adds the server hits after the loaded chats, each chat once", () => {
  const row = (id: string): Row => ({ id, title: id, pinned: false, updatedAt: "", preview: null });
  const merged = mergeChatRows([row("a"), row("b")], [row("b"), row("c")]);
  assert.deepEqual(merged.map((r) => r.id), ["a", "b", "c"]);
  assert.deepEqual(mergeChatRows([], []), []);
});

const USER_AGENTS = {
  Mac: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
  Windows: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
};

for (const [name, element] of [
  ["global search", React.createElement(GlobalSearch)],
  ["docs search", React.createElement(DocsSearch, { locale: "en", dir: "ltr", labels: {} })],
] as const) {
  for (const [system, key] of [["Mac", "⌘"], ["Windows", "Ctrl"]] as const) {
    void test(`the ${name} shortcut shows ${key} on ${system}, after a clean hydration`, async (t) => {
      const app = React.createElement(TooltipProvider, null, element);
      const html = renderToString(app);
      const dom = new JSDOM(`<div id="root">${html}</div>`, { url: "https://example.test/" });
      dom.window.HTMLElement.prototype.scrollIntoView = () => {};
      dom.window.HTMLElement.prototype.scrollTo = () => {};
      const globals = {
        window: Object.assign(dom.window, { __APP_MESSAGES__: messages }),
        document: dom.window.document,
        navigator: { userAgent: USER_AGENTS[system] },
        MutationObserver: dom.window.MutationObserver,
        IS_REACT_ACT_ENVIRONMENT: true,
      };
      const before = Object.keys(globals).map(
        (id) => [id, Object.getOwnPropertyDescriptor(globalThis, id)] as const,
      );
      t.after(() => {
        dom.window.close();
        for (const [id, descriptor] of before) {
          if (descriptor) Object.defineProperty(globalThis, id, descriptor);
          else Reflect.deleteProperty(globalThis, id);
        }
      });
      for (const [id, value] of Object.entries(globals)) {
        Object.defineProperty(globalThis, id, { configurable: true, writable: true, value });
      }
      const label = () =>
        [...dom.window.document.querySelectorAll("button kbd")].slice(0, 2).map((k) => k.textContent);
      assert.deepEqual(label(), ["⌘", "K"], "the server render");

      const { hydrateRoot } = await import("react-dom/client");
      const errors: unknown[] = [];
      const container = dom.window.document.getElementById("root")!;
      const root = await React.act(async () =>
        hydrateRoot(container, app, { onRecoverableError: (error) => errors.push(error) }),
      );
      assert.deepEqual(label(), [key, "K"]);
      assert.deepEqual(errors, []);
      await React.act(async () => root.unmount());
    });
  }
}
void test("a new text scrolls the results to the top, a late chat answer does not", async () => {
  const dom = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
  const { window } = dom;
  const scrolls: number[] = [];
  window.Element.prototype.scrollIntoView = () => {};
  window.Element.prototype.scrollTo = ((_x: number, y: number) =>
    void scrolls.push(y)) as typeof window.Element.prototype.scrollTo;
  Object.assign(globalThis, {
    window,
    document: window.document,
    HTMLElement: window.HTMLElement,
    MutationObserver: window.MutationObserver,
    requestAnimationFrame: window.requestAnimationFrame.bind(window),
    cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  let answer: (rows: unknown[]) => void = () => {};
  search = (query) =>
    query ? new Promise((resolve) => (answer = resolve)) : Promise.resolve([]);
  const { createRoot } = await import("react-dom/client");
  const container = window.document.createElement("div");
  window.document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () => root.render(React.createElement(GlobalSearch)));
    await React.act(async () => container.querySelector("button")!.click());
    const input = container.querySelector("input")!;
    scrolls.length = 0;
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        "o",
      );
      input.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    assert.deepEqual(scrolls, [0]);
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 450)));
    const before = container.querySelectorAll('[role="option"]').length;
    await React.act(async () =>
      answer([{ id: "late", title: "other", pinned: false, updatedAt: "", preview: null }]),
    );
    assert.equal(container.querySelectorAll('[role="option"]').length, before + 1);
    assert.deepEqual(scrolls, [0]);
  } finally {
    await React.act(async () => root.unmount());
    window.close();
  }
});

void test("no matches shows only after the chats answer, and a failed answer says so", async () => {
  const { window } = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
  window.Element.prototype.scrollIntoView = () => {};
  window.Element.prototype.scrollTo = () => {};
  Object.assign(globalThis, {
    window,
    document: window.document,
    HTMLElement: window.HTMLElement,
    MutationObserver: window.MutationObserver,
    requestAnimationFrame: window.requestAnimationFrame.bind(window),
    cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  // A failed read resolves to null, as `listConversations` does.
  let settleList: (rows: unknown[] | null) => void = () => {};
  let settleSearch: (rows: unknown[] | null) => void = () => {};
  search = (query) =>
    new Promise((resolve) => {
      if (query) settleSearch = resolve;
      else settleList = resolve;
    });
  const { createRoot } = await import("react-dom/client");
  const container = window.document.createElement("div");
  window.document.body.append(container);
  const root = createRoot(container);
  const type = (value: string) =>
    React.act(async () => {
      const input = container.querySelector("input")!;
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
  const pause = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 450)));
  const none = messages["app.shell.search.no_matches"]!;
  const failed = messages["sidebar.chats.load_failed"]!;
  try {
    await React.act(async () => root.render(React.createElement(GlobalSearch)));
    await React.act(async () => container.querySelector("button")!.click());
    await React.act(async () =>
      [...container.querySelectorAll<HTMLElement>('[role="radio"]')]
        .find((b) => b.textContent === messages["app.shell.search.scope.chats"])!
        .click(),
    );
    await type("zzz");
    await pause();
    // The list answers first; the text search still runs.
    await React.act(async () => settleList([]));
    assert.ok(!container.textContent!.includes(none));
    await React.act(async () => settleSearch(null));
    assert.ok(container.textContent!.includes(failed));
    assert.ok(!container.textContent!.includes(none));
    // Without a text only the list counts, and the list did answer.
    await type("");
    assert.ok(!container.textContent!.includes(failed));
    assert.ok(container.textContent!.includes(none));
    await type("zzzz");
    await pause();
    await React.act(async () => settleSearch([]));
    assert.ok(container.textContent!.includes(none));
    // A failed list says so too, and does not count as an empty one.
    await React.act(async () => root.render(React.createElement(GlobalSearch, { key: "again" })));
    await React.act(async () => container.querySelector("button")!.click());
    await React.act(async () =>
      [...container.querySelectorAll<HTMLElement>('[role="radio"]')]
        .find((b) => b.textContent === messages["app.shell.search.scope.chats"])!
        .click(),
    );
    await React.act(async () => settleList(null));
    assert.ok(container.textContent!.includes(failed));
    assert.ok(!container.textContent!.includes(none));
  } finally {
    await React.act(async () => root.unmount());
    window.close();
  }
});

void test("typing during a slow chat list keeps the wait of the list", async (t) => {
  const { window } = new JSDOM("<!doctype html><html><body></body></html>", {
    pretendToBeVisual: true,
  });
  window.Element.prototype.scrollIntoView = () => {};
  window.Element.prototype.scrollTo = () => {};
  Object.assign(globalThis, {
    window,
    document: window.document,
    HTMLElement: window.HTMLElement,
    MutationObserver: window.MutationObserver,
    requestAnimationFrame: window.requestAnimationFrame.bind(window),
    cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  search = () => new Promise(() => {});
  let now = 0;
  t.mock.method(performance, "now", () => now);
  t.mock.timers.enable({ apis: ["setInterval"] });
  const { createRoot } = await import("react-dom/client");
  const container = window.document.createElement("div");
  window.document.body.append(container);
  const root = createRoot(container);
  const pass = (ms: number) =>
    React.act(async () => {
      now += ms;
      t.mock.timers.tick(ms);
    });
  const progress = () => container.querySelectorAll('[role="progressbar"]').length;
  try {
    await React.act(async () => root.render(React.createElement(GlobalSearch)));
    await React.act(async () => container.querySelector("button")!.click());
    await pass(6000);
    assert.equal(progress(), 1);
    await React.act(async () => {
      const input = container.querySelector("input")!;
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        "zzz",
      );
      input.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    assert.equal(progress(), 1, "the wait of the list goes on");
  } finally {
    await React.act(async () => root.unmount());
    window.close();
  }
});
