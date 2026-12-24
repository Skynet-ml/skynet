/*
 * node --test cannot load .tsx, so page.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * node --test src/app/chat/page.render.test.ts
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM, VirtualConsole } from "jsdom";
import type { EditorView } from "prosemirror-view";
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
  const body = await answer(String(input), init);
  if (body === undefined) throw new TypeError("offline");
  if (body instanceof Response) return body;
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";

// The model catalog's own fetch fails here, so it falls back to this stored copy.
const managedModel = {
  value: "openrouter/a/b",
  label: "Model B",
  provider: "openrouter",
  available: true,
  supports_thinking: true,
  supports_vision: false,
  is_default: true,
};
dom.window.localStorage.setItem(
  "app:model-catalog",
  JSON.stringify({ ts: 0, data: { providers: [], models: [managedModel] } }),
);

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
const { CHAT_MODE_LABEL } = await import("@/shared/lib/chat-mode");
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
  /** Show /chat at another query string, as a link to a chat does. */
  const goTo = (query: string) =>
    React.act(async () =>
      root.render(
        <AppRouterContext.Provider value={router as never}>
          <PathnameContext.Provider value="/chat">
            <SearchParamsContext.Provider value={new URLSearchParams(query) as never}>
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
  await goTo(search);
  return { container, root, goTo };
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

// SKY-1405: with no budget nothing can review a call, so the chat must not show or send Auto.
void test("the approval mode leaves Auto with an empty wallet and returns with the budget", async () => {
  dom.window.localStorage.setItem("app.prefs.agent.trust-mode", JSON.stringify("auto"));
  let cents = 500;
  answer = (url) =>
    new URL(url).pathname.endsWith("/billing/wallet")
      ? { balance_cents: cents, usage: [], pricing: null }
      : undefined;
  const { container, root } = await renderChat();
  const modeAfterRead = async () => {
    await React.act(async () => {
      dom.window.dispatchEvent(new dom.window.Event("wallet-changed"));
      await new Promise((r) => setTimeout(r, 200));
    });
    return container.querySelector('[aria-label^="Permissions: "]')?.getAttribute("aria-label");
  };
  try {
    const auto = `Permissions: ${CHAT_MODE_LABEL.auto()}`;
    assert.equal(await modeAfterRead(), auto);
    cents = 0;
    assert.equal(await modeAfterRead(), "Permissions: Supervised");
    cents = 500;
    assert.equal(await modeAfterRead(), auto);
    assert.deepEqual(pageErrors.splice(0).map((e) => e.message), []);
  } finally {
    await React.act(async () => root.unmount());
    dom.window.localStorage.removeItem("app.prefs.agent.trust-mode");
    answer = () => undefined;
  }
});

/** Read the approval mode that the chat's chip names, after the app settled. */
const shownMode = async (container: HTMLElement, ms = 300) => {
  await React.act(async () => new Promise((r) => setTimeout(r, ms)));
  return container
    .querySelector('[aria-label^="Permissions: "]')
    ?.getAttribute("aria-label")
    ?.replace("Permissions: ", "");
};

/** One agent stream: its events, then its end. */
const reply = (...events: Array<[string, unknown]>) =>
  new Response(
    events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
    { headers: { "Content-Type": "text/event-stream" } },
  );

/** Write a message in the composer and send it. */
const sendHello = async (container: HTMLElement) => {
  const box = container.querySelector<HTMLElement & { pmView: EditorView }>(".ProseMirror")!;
  await React.act(async () => box.pmView.dispatch(box.pmView.state.tr.insertText("hello")));
  await React.act(async () =>
    box.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
    ),
  );
};

/** Pick a model in the composer's menu and read the approval mode after it. */
const pickModel = async (container: HTMLElement, label: string) => {
  const trigger = container.querySelector('button[aria-label^="Choose a model"]')!;
  const toggle = () =>
    React.act(async () =>
      trigger.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      ),
    );
  await toggle();
  // A model with an effort slider shows it first, with a button to the list.
  const list = document.querySelector<HTMLElement>('button[aria-label^="Choose a model: "]');
  if (list) await React.act(async () => list.click());
  const find = () =>
    [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((item) =>
      item.textContent?.endsWith(label),
    );
  // A side with several sources shows one of them at a time.
  for (const tab of document.querySelectorAll<HTMLElement>(".model-view-toggle button")) {
    if (find()) break;
    await React.act(async () => tab.click());
  }
  const row = find();
  assert.ok(row, `no row ${label}`);
  await React.act(async () => row.click());
  // The menu goes back to the slider after a pick.
  if (document.querySelector('[role="menu"]')) await toggle();
  return shownMode(container);
};

const meta = (id: string): [string, unknown] => [
  "conversation_meta",
  { conversation_id: id, title: id },
];
const usedUp: [string, unknown] = ["error", { error: "used up", code: "provider_quota" }];
const done: [string, unknown] = ["done", { assistant_message: "ok", model: "m" }];

// SKY-1405: on the Mac the source that pays for the review is the CLI's plan or the user's own key.
void test("the Mac chat offers Auto by the model's CLI, the CLI's plan and the user's key", async () => {
  const appWindow = dom.window as unknown as { __APP_ENV__?: unknown };
  const auto = CHAT_MODE_LABEL.auto();
  const storage = dom.window.localStorage;
  storage.setItem("app.prefs.agent.trust-mode", JSON.stringify("auto"));
  const plan = (used_percent: number) => ({
    clis: [
      {
        cli: "claude",
        quota: {
          status: "ok",
          windows: [{ window: "5h", used_percent, resets_at: "2099-01-01T00:00:00Z" }],
        },
      },
    ],
  });
  // The report of an earlier app start.
  storage.setItem("skynet.localCliUsage", JSON.stringify(plan(100)));
  appWindow.__APP_ENV__ = { localMode: true };
  const cliRow = (value: string, capabilities: string[]) => ({
    value,
    label: value,
    provider: value.split("/")[0],
    reasoning_efforts: [],
    capabilities,
  });
  let cliRows = [cliRow("claude-code/m", ["auto_review"])];
  let turn: Promise<Response> | null = null;
  const sentModes: string[] = [];
  answer = (url, init) => {
    const { pathname } = new URL(url);
    if (pathname.endsWith("/local/host-cli/models")) return { models: cliRows, signed_out: [] };
    if (pathname.endsWith("/local/cli-usage")) return plan(10);
    if (pathname.endsWith("/billing/byok/models"))
      return {
        providers: [{ slug: "openrouter", label: "OpenRouter" }],
        models: [{ ...managedModel, byok_provider: "openrouter" }],
      };
    if (typeof init?.body === "string" && init.body.includes('"user_message"') && turn) {
      sentModes.push(String((JSON.parse(init.body) as { trust_mode?: unknown }).trust_mode));
      return turn;
    }
    return undefined;
  };
  const { container, root } = await renderChat();
  const { useLocalCliUsage } = await import("@/features/local-usage/hooks/use-local-cli-usage");
  const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime/lib/add-provider");
  const UsageTab = () => (useLocalCliUsage(), null);
  const usageRoot = createRoot(document.createElement("div"));
  const setCliRows = (rows: typeof cliRows) => {
    cliRows = rows;
    dom.window.dispatchEvent(new dom.window.Event(PROVIDERS_CHANGED_EVENT));
  };
  const send = async (next: Promise<Response>) => {
    turn = next;
    await sendHello(container);
  };
  try {
    assert.equal(await shownMode(container, 800), "Supervised", "the stored report: plan used up");
    await React.act(async () => usageRoot.render(<UsageTab />));
    assert.equal(await shownMode(container), auto, "a new read shows budget");
    setCliRows([cliRow("opencode/m", ["steer"])]);
    assert.equal(await shownMode(container), "Supervised", "a CLI with no review of its own");

    setCliRows([]);
    assert.equal(await shownMode(container), auto, "the user's own key");
    await send(Promise.resolve(reply(["error", { error: "used up", code: "provider_quota" }])));
    assert.equal(await shownMode(container), "Supervised", "the key is used up");
    let finish!: (response: Response) => void;
    await send(new Promise((resolve) => (finish = resolve)));
    assert.equal(await shownMode(container), "Supervised", "a running turn proves nothing yet");
    finish(reply(["done", { assistant_message: "ok", model: "m" }]));
    assert.equal(await shownMode(container), auto, "a later turn ran on the key");
    assert.deepEqual(sentModes, ["auto", "supervised"]);

    // The button steps past Auto where the source cannot review.
    setCliRows([cliRow("opencode/m", ["steer"])]);
    await shownMode(container);
    const tap = async () => {
      await React.act(async () =>
        container.querySelector<HTMLButtonElement>('[aria-label^="Permissions: "]')!.click(),
      );
      return shownMode(container);
    };
    assert.equal(await tap(), CHAT_MODE_LABEL.auto_accept_edits());
    assert.equal(await tap(), CHAT_MODE_LABEL.full_access());
  } finally {
    await React.act(async () => {
      root.unmount();
      usageRoot.unmount();
    });
    delete appWindow.__APP_ENV__;
    storage.removeItem("app.prefs.agent.trust-mode");
    storage.removeItem("skynet.localCliUsage");
    answer = () => undefined;
    pageErrors.splice(0);
  }
});

// SKY-1405: the used-up mark belongs to the saved key, not to the chat on view.
void test("a used-up key stays marked in every chat until that key works or changes", async () => {
  const appWindow = dom.window as unknown as { __APP_ENV__?: unknown };
  const auto = CHAT_MODE_LABEL.auto();
  const storage = dom.window.localStorage;
  storage.setItem("app.prefs.agent.trust-mode", JSON.stringify("auto"));
  appWindow.__APP_ENV__ = { localMode: true };
  // The Mac lists a custom endpoint's key next to the OpenRouter key.
  const other = { ...managedModel, value: "acme::c", label: "Model C", provider: "acme" };
  let turn: Promise<Response> = Promise.resolve(reply());
  answer = (url, init) => {
    const { pathname } = new URL(url);
    if (pathname.endsWith("/local/host-cli/models")) return { models: [], signed_out: [] };
    if (pathname.endsWith("/billing/byok/models"))
      return {
        providers: [
          { slug: "openrouter", label: "OpenRouter" },
          { slug: "acme", label: "Acme" },
        ],
        models: [
          { ...managedModel, byok_provider: "openrouter" },
          { ...other, is_default: false, byok_provider: "acme" },
        ],
      };
    if (typeof init?.body === "string" && init.body.includes('"user_message"')) return turn;
    return undefined;
  };
  const { invalidateByokModelCatalog } = await import("@/shared/lib/model-catalog");
  const { container, root, goTo } = await renderChat();
  const send = async (next: Promise<Response>) => {
    turn = next;
    await sendHello(container);
  };
  const open = async (query: string) => {
    await goTo(query);
    await goTo("");
    return shownMode(container);
  };
  try {
    assert.equal(await shownMode(container, 800), auto);
    // The user picks the other key's model while the turn runs: the mark goes to the turn's key.
    let finish!: (response: Response) => void;
    await send(new Promise((resolve) => (finish = resolve)));
    assert.equal(await pickModel(container, "b"), auto);
    finish(reply(meta("chat-1"), usedUp));
    assert.equal(await shownMode(container), auto, "the other key has its own budget");
    assert.equal(await pickModel(container, "Model C"), "Supervised", "the key is used up");
    assert.equal(await open("new=1"), "Supervised", "a new chat runs on the same key");
    assert.equal(await open("chat=chat-1"), "Supervised", "the first chat again");

    // The key changes while its next turn runs: that turn says nothing about the new key.
    await send(new Promise((resolve) => (finish = resolve)));
    await React.act(async () => invalidateByokModelCatalog());
    assert.equal(await shownMode(container), auto, "a replaced key has an unknown budget");
    finish(reply(usedUp));
    assert.equal(await shownMode(container), auto, "the old key's turn does not mark the new key");
    assert.equal(await open("new=1"), auto);
    assert.equal(await open("chat=chat-1"), auto, "a return to the failed turn marks no key");

    // A turn that ends while another chat shows still marks its key, and a good one clears it.
    for (const [end, mode] of [
      [usedUp, "Supervised"],
      [done, auto],
    ] as const) {
      await open("chat=chat-1");
      await send(new Promise((resolve) => (finish = resolve)));
      await open("new=1");
      finish(reply(end));
      assert.equal(await shownMode(container), mode, "the other chat's turn ended");
    }
  } finally {
    await React.act(async () => root.unmount());
    delete appWindow.__APP_ENV__;
    storage.removeItem("app.prefs.agent.trust-mode");
    answer = () => undefined;
    pageErrors.splice(0);
  }
});

/**
 * Open /chat on a linked Mac: the Local side has an Acme key (its default) and
 * an OpenRouter key, the Web side has Skynet credits ("w", its default) and an
 * Acme key ("k"). A turn runs until the test ends it.
 */
const openKeyChats = async (side: "local" | "hosted" = "local") => {
  const { writeResourcePick } = await import("@/shared/lib/resource-mode");
  const { invalidateByokModelCatalog } = await import("@/shared/lib/model-catalog");
  const appWindow = dom.window as unknown as { __APP_ENV__?: unknown };
  const storage = dom.window.localStorage;
  const stored = { ...storage };
  storage.setItem("app.prefs.agent.trust-mode", JSON.stringify("auto"));
  storage.setItem(
    "skynet.local.hosted-identity",
    JSON.stringify({ name: "n", email: "n@example.test" }),
  );
  appWindow.__APP_ENV__ = { localMode: true };
  const web = { ...managedModel, value: "openrouter/w/w", label: "W", featured: true };
  const webKey = { ...web, value: "acme/k", label: "K", is_default: false, byok_provider: "acme" };
  const turns: Array<{ model: string; end: (...events: Array<[string, unknown]>) => Promise<void> }> =
    [];
  answer = (url, init) => {
    const { pathname } = new URL(url);
    if (pathname.endsWith("/local/host-cli/models")) return { models: [], signed_out: [] };
    if (pathname.endsWith("/local/hosted/models")) return { providers: [], models: [web, webKey] };
    if (pathname.endsWith("/local/hosted/billing/wallet"))
      return { available_cents: 5000, balance_cents: 5000 };
    if (pathname.endsWith("/billing/byok/models"))
      return {
        providers: [
          { slug: "openrouter", label: "OpenRouter" },
          { slug: "acme", label: "Acme" },
        ],
        models: [
          { ...managedModel, byok_provider: "openrouter" },
          { ...managedModel, value: "acme::c", label: "Model C", provider: "acme", byok_provider: "acme" },
        ],
      };
    if (typeof init?.body !== "string" || !init.body.includes('"user_message"')) return undefined;
    const { model } = JSON.parse(init.body) as { model: string };
    return new Promise<Response>((resolve) =>
      turns.push({
        model,
        end: async (...events) => {
          resolve(reply(...events));
          await shownMode(container, 150);
        },
      }),
    );
  };
  writeResourcePick(side);
  const { container, root, goTo } = await renderChat();
  await shownMode(container, 500);
  return {
    container,
    turns,
    // Each step waits for its own effects.
    mode: () => shownMode(container, 0),
    pick: (label: string) => pickModel(container, label),
    send: async () => {
      await sendHello(container);
      await shownMode(container, 150);
    },
    open: async (query: string, on: "local" | "hosted" = "local") => {
      await React.act(async () => writeResourcePick(on));
      await goTo(query);
      await goTo("");
      return shownMode(container, 150);
    },
    changeKeys: () => React.act(async () => invalidateByokModelCatalog()),
    close: async () => {
      await React.act(async () => root.unmount());
      delete appWindow.__APP_ENV__;
      storage.clear();
      for (const [key, value] of Object.entries(stored)) storage.setItem(key, value);
      answer = () => undefined;
      pageErrors.splice(0);
    },
  };
};
const auto = CHAT_MODE_LABEL.auto();

// SKY-1405: the chat on view can be on the other side when a waiting follow-up starts.
for (const [name, act, model] of [
  ["", async () => {}, "acme::c"],
  [" after a pick", (chat) => chat.pick("b"), "openrouter::openrouter/a/b"],
  [" after a key change", async (chat) => {
    await chat.open("new=1", "hosted");
    await chat.changeKeys();
  }, "acme::c"],
] as Array<[string, (chat: Awaited<ReturnType<typeof openKeyChats>>) => Promise<unknown>, string]>)
  void test(`a Local follow-up behind a Web chat marks its own key${name}`, async () => {
    const chat = await openKeyChats();
    try {
      await chat.send();
      await chat.send();
      await act(chat);
      assert.equal(await chat.open("new=1", "hosted"), auto);
      await chat.turns[0]!.end(meta("mac-1"), done);
      assert.deepEqual(chat.turns.map((turn) => turn.model).slice(1), [model]);
      await chat.turns[1]!.end(meta("mac-1"), usedUp);
      assert.equal(await chat.pick("k"), auto, "the Web side's key of the same provider");
      await chat.open("new=1");
      assert.equal(await chat.pick("b"), model === "acme::c" ? auto : "Supervised");
      assert.equal(await chat.pick("Model C"), model === "acme::c" ? "Supervised" : auto);
    } finally {
      await chat.close();
    }
  });

void test("a Web follow-up behind a Local chat changes no mark of a Local key", async () => {
  for (const [row, end, web] of [
    ["w", done, auto],
    ["k", done, auto],
    ["k", usedUp, "Supervised"],
  ] as const) {
    const chat = await openKeyChats("hosted");
    try {
      await chat.pick(row);
      await chat.send();
      await chat.send();
      await chat.open("new=1");
      // "w" also runs on the Mac, on the same credits.
      if (row === "w") await chat.pick("Model C");
      const other = end === done;
      if (other) {
        await chat.send();
        await chat.turns[1]!.end(meta("mac-1"), usedUp);
      }
      const local = other ? "Supervised" : auto;
      assert.equal(await chat.mode(), local);
      await chat.turns[0]!.end(meta("web-1"), done);
      const model = row === "w" ? "openrouter/w/w" : "acme/k";
      assert.equal(chat.turns.at(-1)!.model, model, "the Web follow-up runs");
      await chat.turns.at(-1)!.end(meta("web-1"), end);
      assert.equal(await chat.mode(), local);
      assert.equal(await chat.open("new=1", "hosted"), web);
    } finally {
      await chat.close();
    }
  }
});

// SKY-1405: turns of several chats run at once on one key, so an old turn can end after a new one.
void test("a good end clears only the used-up mark that its turn started with", async () => {
  const chat = await openKeyChats();
  let count = 0;
  /** Start a turn in a new chat; the result ends it. */
  const start = async () => {
    await chat.open("new=1");
    await chat.send();
    const turn = chat.turns.at(-1)!;
    assert.equal(chat.turns.length, ++count);
    const id = `mac-${count}`;
    return async (event: [string, unknown]) => {
      await turn.end(meta(id), event);
      return chat.mode();
    };
  };
  const broken: [string, unknown] = ["error", { error: "broken" }];
  try {
    let older = await start();
    let newer = await start();
    assert.equal(await newer(usedUp), "Supervised");
    assert.equal(await older(done), "Supervised", "the older turn started before the mark");

    older = await start();
    newer = await start();
    assert.equal(await newer(usedUp), "Supervised");
    assert.equal(await older(done), "Supervised", "the second failure is a newer mark");

    older = await start();
    newer = await start();
    assert.equal(await older(broken), "Supervised", "another error proves nothing");
    assert.equal(await newer(done), auto, "a turn that started after the last failure");

    older = await start();
    newer = await start();
    assert.equal(await older(done), auto);
    assert.equal(await newer(usedUp), "Supervised", "the reverse order");

    await start();
    const stop = chat.container.querySelector<HTMLElement>('button[aria-label^="Stop"]');
    assert.ok(stop, "the turn shows Stop");
    await React.act(async () => stop.click());
    assert.equal(await chat.mode(), "Supervised", "a stopped turn proves nothing");

    older = await start();
    await chat.changeKeys();
    assert.equal(await chat.mode(), auto, "a changed key has an unknown budget");
    newer = await start();
    assert.equal(await newer(usedUp), "Supervised");
    assert.equal(await older(done), "Supervised", "the old key's turn does not clear the new key");
  } finally {
    await chat.close();
  }
});
