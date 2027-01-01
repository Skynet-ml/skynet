/*
 * Mounts the pop-out parts in jsdom, with a fake desktop app behind the bridge.
 * pop-out.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/dashboard",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLAnchorElement: dom.window.HTMLAnchorElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  FocusEvent: dom.window.FocusEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  // A right-click menu places itself at a DOMRect of the pointer.
  DOMRect: dom.window.DOMRect,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The session provider listens on a BroadcastChannel, which keeps Node alive after the tests.
  BroadcastChannel: undefined,
  // The poppers of the dropdown menus and the tooltips measure size.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
Object.assign(dom.window, { matchMedia: globalThis.matchMedia });
const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { toast } = await import("react-toastify");
const { ChatHeader } = await import("@/features/agent-panel/components/ChatHeader");
const { usePopOut } = await import("@/features/agent-panel/hooks/use-pop-out");
const { setConversationArchived } = await import("@/features/agent-panel/lib/conversation-api");
const { SidebarChats } = await import("@/features/sidebar/components/SidebarMode");
const { noteEngineChat } = await import("@/features/local-engine/chats");
const { PopOutShell } = await import("@/shared/layout/pop-out-shell");
const { LocaleProvider, ThemeProvider } = await import("@/shared/providers");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { SettingsModalProvider } = await import("@/features/settings");
const { BalanceProvider, ByokKeysProvider } = await import("@/features/billing");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { BroadcastCover, useGuestTitle } = await import("@/features/broadcast-mode");
const { at } = (await import("next/navigation")) as unknown as { at: { path: string; search: string } };
const { AwayChat } = await import("./AwayChat");
const { setAwayChat } = await import("../bridge");

after(() => dom.window.close());

const NOW = new Date().toISOString();
const chat = (id: string) => ({
  id,
  folder: "/repo",
  title: `Chat ${id}`,
  status: "idle",
  interactionMode: "default",
  branch: null,
  worktreePath: null,
  archived: false,
  pinned: false,
  needsAnswer: false,
  done: false,
  wakesAt: null,
  group: null,
  tags: [],
  createdAt: NOW,
  updatedAt: NOW,
});

const realFetch = globalThis.fetch;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = String(input);
  if (url.endsWith("/threads/setArchived"))
    return new Response(JSON.stringify({ result: null }), { status: 200 });
  if (url.includes("/agent/conversations")) return new Response("[]", { status: 200 });
  // The engine's own list never comes in this test, so the saved copy stays in use.
  if (url.includes("/local/engine/") && !url.endsWith("/status")) return new Promise(() => {});
  return new Response("null", { status: 404 });
}) as typeof fetch;
after(() => {
  globalThis.fetch = realFetch;
});

/** The calls of the page to the desktop app. */
const calls: string[] = [];
let opens: () => Promise<boolean | null> = async () => true;
let changed: (chats: string[]) => void = () => {};
let goes: (path: string) => void = () => {};

/** Start a window of the Mac app: `own` is the chat of a small window. */
function start({ own = null, popped = [], local = true }: { own?: string | null; popped?: string[]; local?: boolean } = {}) {
  Object.assign(dom.window, {
    __APP_ENV__: { apiUrl: "https://example.test/api", localMode: local },
    skynetDesktop: {
      popOut: {
        chat: own,
        state: async () => popped,
        open: (id: string) => (calls.push(`open ${id}`), opens()),
        close: async (id: string) => void calls.push(`close ${id}`),
        back: async (id: string) => (calls.push(`back ${id}`), true),
        go: async (path: string) => (calls.push(`go ${path}`), true),
        onChanged: (listener: typeof changed) => ((changed = listener), () => {}),
        onGo: (listener: typeof goes) => ((goes = listener), () => {}),
      },
    },
  });
  window.localStorage.clear();
  resetLayoutHintsForTests();
  calls.length = 0;
  opens = async () => true;
  setAwayChat(null);
  noteEngineChat(chat("a") as never);
}

const settle = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 30)));

async function mount(children: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider
        session={{ user: { email: "fixture@example.test" }, expires: "2099-01-01" }}
        refetchOnWindowFocus={false}
      >
        <LocaleProvider initialLocale="en">
          <TooltipProvider>{children}</TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  await settle();
  return {
    container,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}
const button = (text: string) =>
  [...document.querySelectorAll<HTMLElement>("button")].find(
    (el) => el.textContent?.includes(text) || el.getAttribute("aria-label") === text,
  );
async function click(text: string) {
  const el = button(text);
  assert.ok(el, `${text}: ${document.body.textContent}`);
  await React.act(async () => el.click());
  await settle();
}
const header = (id: string) => (
  <ChatHeader
    title="Tune the prompt"
    messages={[{ role: "user", content: "hi" }]}
    onRename={null}
    conversationId={id}
    workspace={{ open: false, toggle: () => {} }}
  />
);

void test("the row menu of a chat opens its window", async () => {
  start();
  const view = await mount(<SidebarChats active />);
  try {
    await click("More actions");
    await click(msg("pop_out.open"));
    assert.deepEqual(calls, ["open a"]);
  } finally {
    await view.unmount();
  }
});

void test("the header menu opens the window, and a failure shows Skynet's words", async () => {
  start();
  const said: unknown[] = [];
  const error = mock.method(toast, "error", (text: unknown) => said.push(text));
  const view = await mount(header("a"));
  try {
    for (const answer of [async () => true, async () => false, async () => Promise.reject(new Error("raw"))]) {
      opens = answer;
      await click("Share");
      await click(msg("pop_out.open"));
    }
    assert.deepEqual(calls, ["open a", "open a", "open a"]);
    assert.deepEqual(said, [msg("pop_out.failed"), msg("pop_out.failed")]);
  } finally {
    error.mock.restore();
    await view.unmount();
  }
});

void test("the item is absent on the web, for a chat of the server and in a small window", async () => {
  for (const [options, id] of [
    [{ local: false }, "a"],
    [{}, "server-chat"],
    [{ own: "a" }, "a"],
  ] as const) {
    start(options);
    const view = await mount(header(id));
    try {
      await click("Share");
      assert.equal(button(msg("pop_out.open")), undefined, JSON.stringify(options));
      assert.equal(view.container.textContent?.includes("Tune the prompt"), !("own" in options));
    } finally {
      await view.unmount();
    }
  }
});

const seen: string[] = [];
let picks: ReturnType<typeof usePopOut>;
/** A panel that shows `shown` and records what the hook asks for. */
function Panel({ shown }: { shown: string | null }) {
  const [current, setCurrent] = React.useState(shown);
  picks = usePopOut({
    shownChatId: current,
    busyChatIds: NONE,
    showBlank: () => (seen.push("blank"), setCurrent(null)),
    leave: (id) => void seen.push(`leave ${id}`),
    pick: (id) => (seen.push(`pick ${id}`), setCurrent(id)),
    push: (href) => void seen.push(`push ${href}`),
  });
  return <AwayChat>{"the chat"}</AwayChat>;
}
const NONE: ReadonlySet<string> = new Set();

void test("the main window lets go of a popped-out chat, shows the notice and takes the chat back", async () => {
  start();
  seen.length = 0;
  const view = await mount(<Panel shown="a" />);
  try {
    assert.equal(view.container.textContent, "the chat");
    await React.act(async () => changed(["a"]));
    assert.deepEqual([...new Set(seen)], ["blank", "leave a"]);
    assert.ok(view.container.textContent?.includes(msg("pop_out.away_title")));
    await click(msg("pop_out.show"));
    await click(msg("pop_out.return_here"));
    assert.deepEqual(calls, ["open a", "back a"]);

    seen.length = 0;
    await React.act(async () => changed([]));
    assert.deepEqual(seen, ["pick a"]);
    assert.equal(view.container.textContent, "the chat");
    await React.act(async () => goes("/chat?chat=a"));
    assert.deepEqual(seen, ["pick a", "push /chat?chat=a"]);
  } finally {
    await view.unmount();
  }
});

void test("a pick of a popped-out chat shows the notice, and another chat or a new chat ends it", async () => {
  start({ popped: ["a"] });
  const view = await mount(<Panel shown={null} />);
  const notice = () => view.container.textContent !== "the chat";
  try {
    let kept = false;
    await React.act(async () => void (kept = picks.keepsChat("a")));
    assert.deepEqual([kept, notice()], [true, true]);
    await React.act(async () => void (kept = picks.keepsChat("b")));
    assert.deepEqual([kept, notice()], [false, false]);
    await React.act(async () => void picks.keepsChat("a"));
    await React.act(async () => void (kept = picks.keepsNew("/chat?new=1")));
    assert.deepEqual([kept, notice()], [false, false]);
  } finally {
    await view.unmount();
  }
});

void test("a small window sends another chat and a new chat to the main window", async () => {
  start({ own: "a", popped: ["a"] });
  seen.length = 0;
  const view = await mount(<Panel shown="a" />);
  try {
    assert.equal(picks.keepsChat("a"), false);
    assert.equal(picks.keepsChat("b"), true);
    assert.equal(picks.keepsNew("/chat?new=1"), true);
    assert.deepEqual(calls, ["go /chat?chat=b", "go /chat?new=1"]);
    assert.deepEqual(seen, []);
  } finally {
    await view.unmount();
  }
  // A fork replaced the chat of the window.
  calls.length = 0;
  const forked = await mount(<Panel shown="fork" />);
  try {
    assert.deepEqual(calls, ["go /chat?chat=fork"]);
    assert.deepEqual(seen, ["pick a"]);
  } finally {
    await forked.unmount();
  }
});

void test("the small window has the chat's title, a way back, and sends other pages away", async () => {
  start({ own: "a", popped: ["a"] });
  const view = await mount(
    <BalanceProvider>
      <ByokKeysProvider>
        <UserPrefsProvider>
          <ThemeProvider>
            <SettingsModalProvider>
              <PopOutShell chat="a" dir="ltr">
                <p>{"page"}</p>
              </PopOutShell>
            </SettingsModalProvider>
          </ThemeProvider>
        </UserPrefsProvider>
      </ByokKeysProvider>
    </BalanceProvider>,
  );
  try {
    assert.ok(view.container.querySelector("header.app-shell-header"));
    assert.ok(view.container.textContent?.includes("page"));
    // The mocked page is /dashboard, which belongs in the main window.
    assert.deepEqual(calls, ["go /dashboard"]);
    await click(msg("pop_out.return"));
    assert.deepEqual(calls, ["go /dashboard", "back a"]);
    assert.equal(view.container.querySelector("h1")?.textContent, "Chat a");
  } finally {
    await view.unmount();
  }
});

void test("an archived chat closes its window and its notice", async () => {
  start({ popped: ["a"] });
  setAwayChat("a");
  const view = await mount(<AwayChat>{"the chat"}</AwayChat>);
  try {
    await React.act(async () => void (await setConversationArchived("a", true)));
    assert.deepEqual(calls, ["close a"]);
    assert.equal(view.container.textContent, "the chat");
  } finally {
    await view.unmount();
  }
});

void test("the key of the pop-out command opens the chat on view in its own window", async () => {
  start();
  const view = await mount(<SidebarChats active />);
  const press = async (key: string) => {
    await React.act(async () => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", {
          key,
          code: `Key${key.toUpperCase()}`,
          altKey: true,
          bubbles: true,
          cancelable: true,
        }),
      );
    });
    await settle();
  };
  try {
    setKeyRules([{ command: "thread.popout", key: "alt+p" }]);
    await press("p");
    assert.deepEqual(calls, [], "no chat is on view on this page");
    Object.assign(at, { path: "/chat", search: "chat=a" });
    await view.unmount();
    const onChat = await mount(<SidebarChats active />);
    try {
      await press("k");
      assert.deepEqual(calls, [], "another key does nothing");
      await press("p");
      assert.deepEqual(calls, ["open a"]);
    } finally {
      await onChat.unmount();
    }
  } finally {
    setKeyRules(null);
    Object.assign(at, { path: "/dashboard", search: "" });
  }
});

void test("the small window shows the quit hint of its own keys", async () => {
  start({ own: "a" });
  let hint: (next: unknown) => void = () => {};
  const { skynetDesktop } = dom.window as unknown as { skynetDesktop: Record<string, unknown> };
  skynetDesktop.behaviour = {
    onQuitHint: (listener: typeof hint) => {
      hint = listener;
      return () => {};
    },
  };
  const { PopOutWindow } = await import("./PopOut");
  const view = await mount(
    <PopOutWindow title="Chat" onReturn={() => {}}>
      {null}
    </PopOutWindow>,
  );
  await React.act(async () => hint({ state: "down", mode: "hold" }));
  assert.match(view.container.querySelector('[role="status"]')?.textContent ?? "", /Q/);
  await view.unmount();
});

void test("a guest page has the name of the chat, and the plain title while private text is covered", async () => {
  const Guest = ({ name }: { name: string | null }) => {
    useGuestTitle(name);
    return null;
  };
  document.title = "Skynet";
  const view = await mount(<Guest name="Plan for Dana" />);
  try {
    assert.equal(document.title, "Plan for Dana");
    await React.act(async () => setDevicePrefs({ coverPrivate: true }));
    assert.equal(document.title, "Skynet");
    await React.act(async () => setDevicePrefs({ coverPrivate: false }));
    assert.equal(document.title, "Plan for Dana");
  } finally {
    await React.act(async () => setDevicePrefs({ coverPrivate: false }));
    await view.unmount();
  }
  assert.equal(document.title, "Skynet");
});

void test("a popped-out window covers private text while the choice is on", async () => {
  start({ own: "a" });
  Object.assign(dom.window.Document.prototype, { adoptedStyleSheets: [] });
  Object.assign(dom.window, {
    CSSStyleSheet: class {
      replaceSync() {}
    },
  });
  const view = await mount(
    <>
      <BroadcastCover />
      <p>{"write to dana@example.com"}</p>
      <p>{"nothing private"}</p>
    </>,
  );
  const covered = () => view.container.querySelectorAll("[data-private-block]").length;
  try {
    assert.equal(covered(), 0);
    await React.act(async () => setDevicePrefs({ coverPrivate: true }));
    await settle();
    assert.equal(covered(), 1);
  } finally {
    await React.act(async () => setDevicePrefs({ coverPrivate: false }));
    await view.unmount();
  }
});
