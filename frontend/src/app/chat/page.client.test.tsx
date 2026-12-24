/*
 * node --test cannot load .tsx, so page.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * node --test src/app/chat/page.render.test.ts
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM, VirtualConsole } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// An error thrown in a page event handler does not reach the test; jsdom only
// reports it. The test fails on the errors that its run reported.
const pageErrors: Error[] = [];
const virtualConsole = new VirtualConsole()
  .sendTo(console, { omitJSDOMErrors: true })
  .on("jsdomError", (error: Error) => pageErrors.push(error));
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/chat",
  pretendToBeVisual: true,
  virtualConsole,
});

Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  MutationObserver: dom.window.MutationObserver,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  // A Node BroadcastChannel with a listener keeps the process alive after the
  // tests; next-auth's SessionProvider falls back to a no-op channel without one.
  BroadcastChannel: undefined,
  // A wide pane: the file list shows beside the diffs.
  ResizeObserver: class {
    constructor(private readonly callback: (entries: unknown[]) => void) {}
    observe() {
      this.callback([{ contentRect: { width: 1200 } }]);
    }
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
// jsdom does not lay out or scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.HTMLElement.prototype.scrollTo = () => {};
dom.window.scrollTo = () => {};
dom.window.matchMedia = ((query: string) => ({
  matches: false,
  media: query,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
  onchange: null,
  dispatchEvent: () => false,
})) as never;
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  location: dom.window.location,
  history: dom.window.history,
  StorageEvent: dom.window.StorageEvent,
  getSelection: dom.window.getSelection.bind(dom.window),
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
// An API call that a test does not answer fails as a network drop: /chat must still render.
let answer: (url: string, init?: RequestInit) => unknown = () => undefined;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const body = answer(String(input), init);
  if (body === undefined) throw new TypeError("offline");
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";

const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { PathnameContext, SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { SessionProvider } = await import("next-auth/react");
const { WizardStateProvider, GeneralistPanelProvider } = await import("@/features/agent-panel");
const { BalanceProvider, ByokKeysProvider } = await import("@/features/billing");
const { SettingsModalProvider, UserPrefsProvider } = await import("@/features/settings");
const { ExperienceProvider } = await import("@/features/experience");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider, ThemeProvider } = await import("@/shared/providers");
const { GeneralistPanel } = await import("@/features/agent-panel/components/GeneralistPanel");
const { default: ChatPage } = await import("./page");

after(() => dom.window.close());

const router = {
  push() {},
  replace() {},
  refresh() {},
  prefetch() {},
  back() {},
  forward() {},
};

/** Render /chat with the app's providers, at the given query string. */
async function renderChat(search = "") {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container, {
    onUncaughtError: (error) => pageErrors.push(error as Error),
  });
  await React.act(async () =>
    root.render(
      <AppRouterContext.Provider value={router as never}>
        <PathnameContext.Provider value="/chat">
          <SearchParamsContext.Provider value={new URLSearchParams(search) as never}>
            <SessionProvider
              session={{
                user: { name: "Test User", email: "t@example.test" },
                expires: "2099-01-01",
              }}
              refetchOnWindowFocus={false}
            >
              <BalanceProvider>
                <ByokKeysProvider>
                  <UserPrefsProvider>
                    <LocaleProvider initialLocale="en">
                      <ThemeProvider>
                        <TooltipProvider>
                          <ExperienceProvider>
                            <SettingsModalProvider>
                              <WizardStateProvider>
                                <GeneralistPanelProvider>
                                  <ChatPage />
                                  <GeneralistPanel />
                                </GeneralistPanelProvider>
                              </WizardStateProvider>
                            </SettingsModalProvider>
                          </ExperienceProvider>
                        </TooltipProvider>
                      </ThemeProvider>
                    </LocaleProvider>
                  </UserPrefsProvider>
                </ByokKeysProvider>
              </BalanceProvider>
            </SessionProvider>
          </SearchParamsContext.Provider>
        </PathnameContext.Provider>
      </AppRouterContext.Provider>,
    ),
  );
  return { container, root };
}

// SKY-1158: the wizard's budget setters changed on every render, so the Changes
// pane sent new draft files to the agent state on every render, which rendered
// the wizard again: React stopped /chat with "Maximum update depth exceeded".
void test("/chat renders for a new account without an update loop", async () => {
  const { container, root } = await renderChat();
  await React.act(async () => new Promise((r) => setTimeout(r, 200)));
  assert.deepEqual(
    pageErrors.splice(0).map((e) => e.stack ?? e.message),
    [],
    "no uncaught page errors",
  );
  // A new chat's pane opens on the Overview tab, as in Codex.
  assert.ok(container.querySelector("[data-new-tab]"), "the pane shows");
  await React.act(async () => root.unmount());
});

// SKY-1160: the wizard in a chat's Setup tab reported its screen, and the panel
// took it for the /submit wizard: it swapped the chat for a new setup chat, so
// /chat showed a blank chat and the Setup tab closed.
void test("a chat's Setup tab keeps the chat and its messages on view", async () => {
  const at = "2026-12-06T10:00:00Z";
  const chat = {
    id: "chat-1",
    title: "Optimize my prompt",
    pinned: false,
    archived_at: null,
    created_at: at,
    updated_at: at,
  };
  const turns: string[] = [];
  answer = (url, init) => {
    const { pathname } = new URL(url);
    if (typeof init?.body === "string" && init.body.includes('"user_message"'))
      turns.push(pathname);
    if (pathname.endsWith("/wizard/setup-draft/lock"))
      return { held: true, holder: null, agent: false, expires_at: null };
    if ((init?.method ?? "GET") !== "GET") return undefined;
    if (pathname.endsWith("/agent/conversations/chat-1"))
      return {
        ...chat,
        messages: [
          { role: "user", content: "Start an optimization with my dataset", created_at: at },
          { role: "assistant", content: "The setup draft is ready to review", created_at: at },
        ],
        pane_tabs: { tabs: [{ id: "setup", kind: "setup" }], active: "setup" },
      };
    if (pathname.endsWith("/agent/conversations")) return [chat];
    if (pathname.endsWith("/wizard/setup-draft"))
      return { revision: 1, changed: true, draft: null };
    return undefined;
  };
  const { container, root } = await renderChat("chat=chat-1");
  try {
    // Opening the Setup tab starts the chat's setup: there is no Start setup button.
    await React.act(async () => new Promise((r) => setTimeout(r, 800)));
    assert.deepEqual(
      pageErrors.splice(0).map((e) => e.stack ?? e.message),
      [],
      "no uncaught page errors",
    );
    assert.deepEqual(turns, [], "opening Setup sends the agent no turn");
    const text = container.textContent ?? "";
    assert.match(text, /The setup draft is ready to review/, "the chat's messages stay on view");
    assert.doesNotMatch(text, /Hi, how can I help\?/, "no blank new chat replaces the chat");
    assert.ok(
      container.querySelector('[data-tutorial="submit-wizard"]'),
      "the Setup tab shows the wizard",
    );
  } finally {
    await React.act(async () => root.unmount());
    answer = () => undefined;
  }
});

// A computer access card waits only 4 minutes, so it must not stay hidden in a
// chat that full view minimized.
void test("a computer access card opens the minimized chat", async () => {
  const at = "2026-12-06T10:00:00Z";
  const chat = {
    id: "chat-1",
    title: "Tidy my notes",
    pinned: false,
    archived_at: null,
    created_at: at,
    updated_at: at,
  };
  let emit: (state: unknown) => void = () => {};
  const desktop = dom.window as unknown as { skynetDesktop?: unknown };
  desktop.skynetDesktop = {
    computer: {
      state: async () => ({ pending: [], using: null }),
      onChanged: (listener: (state: unknown) => void) => {
        emit = listener;
        return () => {};
      },
      respond: async () => true,
      stop: async () => true,
    },
  };
  answer = (url, init) => {
    const { pathname } = new URL(url);
    if ((init?.method ?? "GET") !== "GET") return undefined;
    if (pathname.endsWith("/agent/conversations/chat-1"))
      return {
        ...chat,
        messages: [
          { role: "user", content: "hello", created_at: at },
          { role: "assistant", content: "ready", created_at: at },
        ],
        pane_tabs: { tabs: [{ id: "changes", kind: "changes" }], active: "changes" },
      };
    if (pathname.endsWith("/agent/conversations")) return [chat];
    if (pathname.endsWith("/wizard/setup-draft"))
      return { revision: 1, changed: true, draft: null };
    return undefined;
  };
  const wait = (ms: number) => React.act(async () => new Promise((r) => setTimeout(r, ms)));
  const { container, root } = await renderChat("chat=chat-1");
  const click = (label: string) =>
    React.act(async () => container.querySelector<HTMLElement>(`[aria-label="${label}"]`)?.click());
  const hidden = () => !!container.querySelector("[data-agent-chat] .invisible.h-0");
  try {
    await wait(800);
    await click("Show workspace");
    await wait(500);
    await click("Enter full view");
    await React.act(async () => {
      container
        .querySelector('section[aria-label="Chat"]')!
        .dispatchEvent(new dom.window.Event("transitionend", { bubbles: true }));
    });
    await wait(50);
    assert.equal(hidden(), true, "full view minimizes the chat");
    await React.act(async () =>
      emit({
        pending: [
          { id: "r", chat: "chat-1", reason: "why", apps: [{ name: "Notes", tier: "full" }] },
        ],
        using: null,
      }),
    );
    await wait(50);
    assert.match(container.textContent ?? "", /Allow for this chat/, "the card shows");
    assert.equal(hidden(), false, "the card opens the chat");
  } finally {
    await React.act(async () => root.unmount());
    delete desktop.skynetDesktop;
    answer = () => undefined;
  }
});

// The real panel: rewind, undo, and a send that replaces the right one of two equal messages.
void test("a rewind hides the turns until the send replaces the stored turn", async () => {
  const at = "2026-12-06T10:00:00Z";
  const chat = {
    id: "chat-1",
    title: "Fix it",
    pinned: false,
    archived_at: null,
    created_at: at,
    updated_at: at,
  };
  const turns: Array<Record<string, unknown>> = [];
  answer = (url, init) => {
    const { pathname } = new URL(url);
    if (typeof init?.body === "string" && init.body.includes('"user_message"'))
      turns.push(JSON.parse(init.body) as Record<string, unknown>);
    if ((init?.method ?? "GET") !== "GET") return undefined;
    if (pathname.endsWith("/agent/conversations/chat-1"))
      return {
        ...chat,
        messages: [
          { role: "user", content: "fix it", created_at: at },
          { role: "assistant", content: "first answer", created_at: at },
          {
            role: "user",
            content: "fix it",
            created_at: at,
            media: [{ id: "shot", name: "shot.png", kind: "image" }],
          },
          { role: "assistant", content: "second answer", created_at: at },
        ],
        pane_tabs: { tabs: [{ id: "changes", kind: "changes" }], active: "changes" },
      };
    if (pathname.endsWith("/agent/conversations")) return [chat];
    if (pathname.endsWith("/wizard/setup-draft"))
      return { revision: 1, changed: true, draft: null };
    return undefined;
  };
  const { container, root } = await renderChat("chat=chat-1");
  const wait = (ms: number) => React.act(async () => new Promise((r) => setTimeout(r, ms)));
  const chatPane = () => container.querySelector('section[aria-label="Chat"]')!;
  const text = () => chatPane().textContent ?? "";
  const editor = () => chatPane().querySelector<HTMLElement>("form .ProseMirror")!;
  const click = async (button: HTMLElement | null | undefined) => {
    assert.ok(button);
    await React.act(async () => button.click());
    await wait(50);
  };
  const rewinds = () => [
    ...chatPane().querySelectorAll<HTMLElement>('[aria-label="Rewind to here"]'),
  ];
  try {
    await wait(800);
    assert.equal(rewinds().length, 2);
    await click(rewinds()[1]);
    assert.equal(editor().textContent, "fix it");
    assert.match(text(), /first answer/);
    assert.doesNotMatch(text(), /second answer/);
    assert.equal(chatPane().querySelector('[aria-label="Regenerate"]'), null);
    assert.equal(turns.length, 0, "the rewind itself sends nothing");

    const undo = [...chatPane().querySelectorAll("button")].find(
      (b) => b.textContent === "Undo rewind",
    );
    await click(undo);
    assert.match(text(), /second answer/);
    assert.equal(editor().textContent, "");

    await click(rewinds()[1]);
    await click(chatPane().querySelector<HTMLElement>('form button[type="submit"]'));
    await wait(100);
    assert.deepEqual(
      turns.map((t) => [t.user_message, t.edit_user_text, t.edit_user_occurrence, t.media_ids]),
      [["fix it", "fix it", 1, ["shot"]]],
      "the send replaces the second of the two equal messages",
    );
    assert.equal(editor().textContent, "");
    assert.doesNotMatch(text(), /second answer|Undo rewind/);
  } finally {
    await React.act(async () => root.unmount());
    answer = () => undefined;
  }
});
