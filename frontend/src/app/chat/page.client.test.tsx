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
import { drawnProps, drawnSince } from "@/shared/ui/agent/__fixtures__/drawn";
import type { ModelTag } from "@/shared/ui/agent/types";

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
  NodeFilter: dom.window.NodeFilter,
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
  // The chat list of the local engine is one long answer; a refusal would start a retry that never ends.
  if (String(input).includes("/local/engine/v1/threads/watch")) return new Promise(() => {});
  const body = await answer(String(input), init);
  if (body === undefined) {
    // A chat on this Mac sends nothing until it knows the CLI accounts.
    if (new URL(String(input), "http://x").pathname.endsWith("/local/host-cli/accounts")) {
      return Response.json({ accounts: {}, chat: {} });
    }
    throw new TypeError("offline");
  }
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
const { toast } = await import("react-toastify");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { PathnameContext, SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { WizardStateProvider, GeneralistPanelProvider, useWizardStateOptional } = await import(
  "@/features/agent-panel"
);
const { forgetChatDraft, patchDraft, saveDrafts, startDrafts } = await import(
  "@/features/agent-panel/lib/composer-drafts"
);
const { DRAFT_KEY_PREFIX } = await import("@/shared/lib/composer-draft-storage");
const { AccountMenu } = await import("@/shared/layout/account-menu");
const { GlobalSearch } = await import("@/shared/layout/global-search");
const { AgenticIde } = await import("@/features/submit/agentic-ide/AgenticIde");
const { announceAccountMissing } = await import("@/shared/lib/account-missing");
const { PrivacyTab } = await import("@/features/settings/components/PrivacyTab");
const { BalanceProvider, ByokKeysProvider } = await import("@/features/billing");
const { SettingsModalProvider, UserPrefsProvider } = await import("@/features/settings");
const { ExperienceProvider } = await import("@/features/experience");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider, SessionProvider, ThemeProvider } = await import("@/shared/providers");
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

/** Render /chat with the app's providers, at the given query string; `extra` mounts beside the panel. */
async function renderChat(search = "", extra: React.ReactNode = null) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container, {
    onUncaughtError: (error) => pageErrors.push(error as Error),
  });
  const show = (link: string) => React.act(async () =>
    root.render(
      <AppRouterContext.Provider value={router as never}>
        <PathnameContext.Provider value="/chat">
          <SearchParamsContext.Provider value={new URLSearchParams(link) as never}>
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
                                  {extra}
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
  await show(search);
  return { container, root, show };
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
  // The Setup tab test below looks for this text to find a blank new chat.
  assert.match(container.textContent ?? "", /Good to see you/, "a new chat greets the user");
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
    assert.doesNotMatch(text, /Good to see you/, "no blank new chat replaces the chat");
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

const at = "2026-12-06T10:00:00Z";
const wait = (ms: number) => React.act(async () => new Promise((r) => setTimeout(r, ms)));
const tagText = "@Model One";
const tags: ModelTag[] = [{ value: "openai/one", label: "Model One", at: [[0, 10]] }];

/** Answer the reads of the saved chats "a", "b" and "c". */
function savedChat(url: string, init?: RequestInit): unknown {
  const { pathname } = new URL(url, "https://example.test");
  if ((init?.method ?? "GET") !== "GET") return undefined;
  const row = (id: string) => ({
    id,
    title: `Chat ${id}`,
    pinned: false,
    archived_at: null,
    created_at: at,
    updated_at: at,
  });
  const id = /\/agent\/conversations\/([abc])$/.exec(pathname)?.[1];
  if (id)
    return {
      ...row(id),
      messages: [
        { role: "user", content: `hello ${id}`, created_at: at },
        { role: "assistant", content: `ready ${id}`, created_at: at },
      ],
    };
  if (pathname.endsWith("/agent/conversations")) return [row("a"), row("b"), row("c")];
  if (pathname.endsWith("/wizard/setup-draft")) return { revision: 1, changed: true, draft: null };
  return undefined;
}

/** Store a draft of chat "a", as an earlier visit left it. */
function storeDraft(text: string, modelTags: ModelTag[] = []) {
  localStorage.clear();
  const view = {
    owner: "t@example.test",
    conversationId: "a",
    sessionKey: "a",
    blank: false,
    setup: false,
  };
  const state = startDrafts(view, null);
  saveDrafts(null, patchDraft(state, state.shown, () => ({ text, modelTags })), localStorage);
}

const storedDrafts = () =>
  Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i)!).filter((key) =>
    key.startsWith(DRAFT_KEY_PREFIX),
  );
const storedTexts = () =>
  storedDrafts()
    .map((key) => localStorage.getItem(key))
    .join();
const editor = (container: HTMLElement) =>
  container.querySelector<HTMLElement & { pmView: EditorView }>(".ProseMirror")!;
const type = (container: HTMLElement, text: string) =>
  React.act(async () => {
    const view = editor(container).pmView;
    view.dispatch(view.state.tr.insertText(text));
  });
const press = (label: string, root: ParentNode = document) =>
  React.act(async () => {
    // The last one: earlier messages carry the same actions as the newest.
    const button = [...root.querySelectorAll<HTMLElement>("button")].findLast(
      (b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === label,
    );
    assert.ok(button, `the "${label}" button shows`);
    button.click();
  });

const send = (container: HTMLElement) =>
  React.act(async () => {
    const button = container.querySelector<HTMLButtonElement>('button[type="submit"]');
    assert.ok(button && !button.disabled, "Send is ready");
    button.click();
  });

let wizard!: NonNullable<ReturnType<typeof useWizardStateOptional>>;
function Probe() {
  wizard = useWizardStateOptional()!;
  return null;
}

void test("line comments stay with the chat they were made in", async () => {
  localStorage.clear();
  const turns: string[] = [];
  answer = (url, init) => {
    if (url.endsWith("/optimizations/generalist-agent")) turns.push(String(init?.body));
    return savedChat(url, init);
  };
  const { container, root, show } = await renderChat("chat=a", <Probe />);
  const open = async (id: string) => {
    await show("");
    await show(`chat=${id}`);
    await wait(100);
  };
  const queued = () => container.innerHTML.includes("Comments for the next message");
  // The file view draws its marks from this list.
  const marks = () => wizard.lineComments.map((c) => c.text);
  try {
    await wait(300);
    await React.act(async () =>
      wizard.addLineComment({ path: "x.py", line: 2, text: "Rename in a" }),
    );
    assert.deepEqual(marks(), ["Rename in a"]);
    assert.ok(queued(), "the composer of a shows its comment");

    await open("b");
    assert.deepEqual(marks(), [], "the file view marks no line in b");
    assert.equal(queued(), false);
    await type(container, "only b");
    await send(container);
    await wait(50);
    assert.equal(turns.length, 1);
    assert.match(turns[0]!, /only b/);
    assert.doesNotMatch(turns[0]!, /Rename in a/, "b's message takes no comment of a");

    await open("a");
    assert.deepEqual(marks(), ["Rename in a"], "b's send kept a's comment");
    await send(container);
    await wait(50);
    assert.match(turns[1]!, /Rename in a/, "a's message takes it");
    assert.deepEqual(marks(), []);

    await React.act(async () => wizard.addLineComment({ path: "x.py", line: 3, text: "Second" }));
    await open("b");
    await React.act(async () => forgetChatDraft("a"));
    await open("a");
    assert.deepEqual(marks(), [], "the deleted chat's comments are gone");
  } finally {
    await React.act(async () => root.unmount());
    answer = () => undefined;
  }
});

// A comment that no longer finds its line would send a wrong one, so Send waits for the user.
void test("a comment whose line is gone holds the message", async (t) => {
  localStorage.clear();
  const info = t.mock.method(toast, "info", () => "");
  const turns: string[] = [];
  answer = (url, init) => {
    if (url.endsWith("/optimizations/generalist-agent")) turns.push(String(init?.body));
    return savedChat(url, init);
  };
  const { container, root } = await renderChat("chat=a", <Probe />);
  try {
    await wait(300);
    await type(container, "please fix");
    await React.act(async () =>
      wizard.addLineComment({ path: "x.py", line: 2, text: "Rename", on: "x = 1\ny = 2\n" }),
    );
    assert.equal(wizard.lineComments[0]!.lost, true, "chat a has no x.py");
    await send(container);
    await wait(50);
    assert.equal(turns.length, 0, "nothing goes out");
    assert.equal(info.mock.callCount(), 1);
    assert.match(String(info.mock.calls[0]!.arguments[0]), /x\.py/, "the user hears which file");
    assert.equal(editor(container).textContent, "please fix", "the text stays");

    await React.act(async () => wizard.removeLineComment(wizard.lineComments[0]!));
    await send(container);
    await wait(50);
    assert.equal(turns.length, 1);
    assert.doesNotMatch(turns[0]!, /Rename/);
  } finally {
    await React.act(async () => root.unmount());
    answer = () => undefined;
  }
});

void test("a new chat keeps its draft when its id comes while another chat is open", async () => {
  localStorage.clear();
  let say: (event: string, data: unknown) => void = () => {};
  let end: () => void = () => {};
  const realFetch = globalThis.fetch;
  answer = savedChat;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (!String(input).endsWith("/optimizations/generalist-agent")) return realFetch(input, init);
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        end = () => controller.close();
        say = (event, data) =>
          controller.enqueue(
            new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
          );
      },
    });
    return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
  }) as typeof fetch;
  const { container, root, show } = await renderChat("", <Probe />);
  try {
    await wait(300);
    await type(container, "first message");
    await send(container);
    await wait(50);
    await type(container, "typed since");
    await show("chat=b");
    await wait(100);
    assert.equal(editor(container).textContent, "", "b has no draft");

    await React.act(async () => say("conversation_meta", { conversation_id: "a", title: "A" }));
    await wait(50);
    assert.equal(editor(container).textContent, "", "nothing of a shows in b");
    // The turn is over, so the next chat change drops the session that sent it.
    await React.act(async () => {
      say("done", { model: "m" });
      end();
    });
    await wait(50);
    for (const id of ["c", "a"]) {
      await show("");
      await show(`chat=${id}`);
      await wait(100);
    }
    assert.equal(editor(container).textContent, "typed since");
  } finally {
    await React.act(async () => root.unmount());
    globalThis.fetch = realFetch;
    answer = () => undefined;
  }
});

void test("the next Send reads a commented file again whose read failed", async (t) => {
  t.mock.method(toast, "info", () => "id");
  const turns: string[] = [];
  answer = (url, init) => {
    if (url.endsWith("/optimizations/generalist-agent")) turns.push(String(init?.body));
    return savedChat(url, init);
  };
  let reads = 0;
  const repo = {
    folder: "repo",
    tree: Promise.resolve({ children: new Map(), files: new Set<string>() }),
    read: async (path: string) => {
      if (path !== "x.py") return { issue: "missing" as const };
      reads++;
      if (reads === 1) throw new TypeError("offline");
      return { text: "import z\nx = 1\ny = 2\n" };
    },
  };
  const { container, root } = await renderChat("chat=a", [
    <Probe key="probe" />,
    <AgenticIde key="ide" chat={null} texts={{}} repo={repo} busy={false} onWrite={() => {}} />,
  ]);
  try {
    await wait(300);
    await type(container, "please fix");
    await React.act(async () =>
      wizard.addLineComment({ path: "x.py", line: 2, text: "Rename", on: "x = 1\ny = 2\n" }),
    );
    await wait(50);
    assert.equal(reads, 1);
    assert.equal(wizard.lineComments[0]!.lost, true);
    await send(container);
    await wait(50);
    assert.equal(turns.length, 0, "the first Send stops");
    assert.equal(reads, 2, "and reads the file again");
    assert.equal(wizard.lineComments[0]!.line, 3);
    await send(container);
    await wait(50);
    assert.equal(turns.length, 1, "the next Send goes");
    assert.match(turns[0]!, /Rename/);
  } finally {
    await React.act(async () => root.unmount());
    localStorage.clear();
    answer = () => undefined;
  }
});

// A failed send does not refill the composer: the message stays in its chat with "Try again".
void test("a send that fails after a chat change stays whole in the chat that sent it", async () => {
  storeDraft(`${tagText} from a`, tags);
  const turns: Array<Record<string, unknown>> = [];
  let drop: () => void = () => {};
  const realFetch = globalThis.fetch;
  answer = (url, init) =>
    url.endsWith("/agent/media") && init?.method === "POST"
      ? { id: "file-1", name: "note.png", kind: "image" }
      : savedChat(url, init);
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (!String(input).endsWith("/optimizations/generalist-agent")) return realFetch(input, init);
    turns.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
    return new Promise((_, reject) => {
      drop = () => reject(new TypeError("offline"));
    });
  }) as typeof fetch;
  URL.createObjectURL = () => "blob:test";
  URL.revokeObjectURL = () => {};
  const { container, root, show } = await renderChat("chat=a", <Probe />);
  const open = async (id: string) => {
    await show("");
    await show(`chat=${id}`);
    await wait(100);
  };
  const chatText = () => container.textContent ?? "";
  try {
    await wait(300);
    assert.match(editor(container).textContent ?? "", /Model One.*from a/);
    const input = container.querySelector<HTMLInputElement>('input[type="file"][multiple]')!;
    Object.defineProperty(input, "files", {
      configurable: true,
      value: [new File([new Uint8Array(3)], "note.png", { type: "image/png" })],
    });
    await React.act(async () => {
      input.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    });
    await wait(100);
    await send(container);
    assert.equal(turns.length, 1);
    await type(container, "typed since in a");
    await open("b");
    await type(container, "draft of b");

    await React.act(async () => drop());
    await wait(50);
    assert.equal(editor(container).textContent, "draft of b", "the open chat keeps its own text");
    assert.doesNotMatch(chatText(), /from a|Model One|Try again/, "nothing of a shows in b");

    await open("a");
    assert.equal(editor(container).textContent, "typed since in a");
    assert.match(chatText(), /from a/, "the failed message shows in its chat");
    await press("Try again", container);
    assert.equal(turns.length, 2);
    for (const field of ["user_message", "conversation_id", "model_tags", "media"])
      assert.deepEqual(turns[1]![field], turns[0]![field], `the retry sends the same ${field}`);
    assert.equal(turns[1]!.conversation_id, "a");
    assert.match(JSON.stringify(turns[1]), /file-1/);
    assert.match(JSON.stringify(turns[1]), /openai\/one/);
    assert.equal(editor(container).textContent, "typed since in a");
  } finally {
    await React.act(async () => root.unmount());
    globalThis.fetch = realFetch;
    answer = () => undefined;
  }
});

/** Pick a file with the composer's file button. */
const pick = (container: HTMLElement, file: File) => {
  const input = container.querySelector<HTMLInputElement>('input[type="file"][multiple]')!;
  Object.defineProperty(input, "files", { configurable: true, value: [file] });
  return React.act(async () => {
    input.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  });
};

/** A small CSV; with `until`, its read ends only after that. */
function csv(until: Promise<void> = Promise.resolve()) {
  const file = new File(["question,answer\nq,a\n"], "rows.csv", { type: "text/csv" });
  for (const read of ["text", "arrayBuffer"] as const) {
    const real = file[read].bind(file) as () => Promise<never>;
    Object.defineProperty(file, read, { value: () => until.then(real) });
  }
  return file;
}

class TestRecorder {
  static isTypeSupported = () => true;
  state = "inactive";
  mimeType = "audio/webm";
  ondataavailable: ((e: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  start() {
    this.state = "recording";
  }
  stop() {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob(["voice"]) });
    this.onstop?.();
  }
}

interface DraftContent {
  /** Put this content alone in the draft on screen. */
  put: (container: HTMLElement) => Promise<unknown>;
  /** What the composer or the comments show while the content is there. */
  shows: RegExp;
}
// Work under way ends when a test calls this.
let finishWork: () => void = () => {};
const work = () => new Promise<void>((resolve) => (finishWork = resolve));
const DRAFT_CONTENT: Record<string, DraftContent> = {
  text: { put: (c) => type(c, "own words"), shows: /own words/ },
  "model tags": { put: async () => {}, shows: /Model One/ },
  "an uploading file": {
    put: (c) => pick(c, new File([new Uint8Array(3)], "note.png", { type: "image/png" })),
    shows: /note\.png/,
  },
  "a dataset card": { put: (c) => pick(c, csv()), shows: /rows\.csv/ },
  "a dataset read under way": { put: (c) => pick(c, csv(work())), shows: /rows\.csv/ },
  "a line comment": {
    put: () =>
      React.act(async () => wizard.addLineComment({ path: "x.py", line: 2, text: "Rename it" })),
    shows: /Rename it/,
  },
  "voice text under way": {
    put: async (c) => {
      await press("Dictate", c);
      await wait(20);
    },
    shows: /spoken words/,
  },
};

/** Render the page with the new chat's draft holding `kind` alone; undefined is an empty draft. */
async function renderDraft(kind: string | undefined, search = "") {
  localStorage.clear();
  finishWork = () => {};
  if (kind === "model tags") {
    const view = {
      owner: "t@example.test",
      conversationId: search ? "a" : null,
      sessionKey: "k",
      blank: !search,
      setup: false,
    };
    const state = startDrafts(view, null);
    const tagged = patchDraft(state, state.shown, () => ({ text: tagText, modelTags: tags }));
    saveDrafts(null, tagged, localStorage);
  }
  const turns: string[] = [];
  const spoken = Promise.withResolvers<void>();
  answer = (url, init) => {
    if (url.endsWith("/optimizations/generalist-agent")) turns.push(String(init?.body));
    if (url.endsWith("/agent/media") && init?.method === "POST")
      return { id: "file-1", name: "note.png", kind: "image" };
    return savedChat(url, init);
  };
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (!/\/transcribe$/.test(new URL(String(input), "https://example.test").pathname))
      return realFetch(input, init);
    await spoken.promise;
    return new Response(JSON.stringify({ text: "spoken words" }), { status: 200 });
  }) as typeof fetch;
  URL.createObjectURL = () => "blob:test";
  URL.revokeObjectURL = () => {};
  Object.defineProperty(dom.window.navigator, "mediaDevices", {
    configurable: true,
    value: {
      enumerateDevices: async () => [],
      getUserMedia: async () => ({ getTracks: () => [], getAudioTracks: () => [] }),
    },
  });
  Object.assign(globalThis, { MediaRecorder: TestRecorder });
  const page = await renderChat(search, <Probe />);
  await wait(300);
  if (kind) await DRAFT_CONTENT[kind]!.put(page.container);
  return {
    ...page,
    turns,
    /** The composer's text, tags and files, and the comments of its draft. */
    held: () => {
      const form = editor(page.container).closest("form")!;
      return form.innerHTML + JSON.stringify(wizard.lineComments);
    },
    endWork: async () => {
      finishWork();
      spoken.resolve();
      await wait(100);
    },
    close: async () => {
      await React.act(async () => page.root.unmount());
      globalThis.fetch = realFetch;
      delete (globalThis as { MediaRecorder?: unknown }).MediaRecorder;
      pageErrors.length = 0;
      localStorage.clear();
      answer = () => undefined;
    },
  };
}

void test("a fork opens the copy with its divider, and the source chat keeps its draft", async () => {
  for (const sourceId of ["a", null]) {
    const p = await renderDraft("model tags", "chat=a");
    const forks: string[] = [];
    const answers = answer;
    answer = (url, init) => {
      const { pathname } = new URL(url, "https://example.test");
      if (pathname.endsWith("/conversations/a/fork")) {
        forks.push(String(init?.body));
        return { id: "f", title: "Chat a fork" };
      }
      if (!pathname.endsWith("/conversations/f")) return answers(url, init);
      return {
        ...(answers(url.replace(/\/f(?=$|\?)/, "/a"), init) as object),
        id: "f",
        title: "Chat a fork",
        forked_from: { id: sourceId, title: "Chat a", user_turns: 1 },
      };
    };
    const text = () => p.container.textContent ?? "";
    const source = () =>
      [...p.container.querySelectorAll("button")].find(
        (b) => b.textContent === "Open source conversation",
      );
    try {
      await wait(100);
      assert.doesNotMatch(text(), /Forked from/);
      assert.ok(p.container.querySelector('[aria-label="Edit from here"]'));
      await press("Fork from this response", p.container);
      await wait(100);
      assert.deepEqual(forks.map((body) => JSON.parse(body)), [{ user_turns: 1 }]);
      assert.match(text(), /ready a/);
      assert.match(text(), /Forked from conversation/);
      assert.match(text().replace(/[\u2066-\u2069]/g, ""), /Forked from Chat a/);
      assert.equal(
        p.container.querySelector('[aria-label="Edit from here"]'),
        null,
        "the source's messages have no edit",
      );
      assert.equal(editor(p.container).textContent, "", "the fork starts with no draft");
      assert.equal(Boolean(source()), sourceId !== null);
      if (!sourceId) continue;
      await React.act(async () => source()!.click());
      await wait(100);
      assert.doesNotMatch(text(), /Forked from/, "the source chat is open");
      assert.match(p.held(), DRAFT_CONTENT["model tags"]!.shows);
      assert.equal(p.turns.length, 0);
    } finally {
      await p.close();
    }
  }
});

for (const kind of Object.keys(DRAFT_CONTENT)) {
  // Send waits for a take's words, and the composer's own tests cover that.
  if (kind === "voice text under way") continue;
  void test(`Send clears a draft with ${kind}`, async () => {
    const p = await renderDraft(kind, "chat=a");
    const { shows } = DRAFT_CONTENT[kind]!;
    try {
      await wait(100);
      const reading = kind === "a dataset read under way";
      if (!reading) assert.match(p.held(), shows);
      await type(p.container, " and go");
      await send(p.container);
      await wait(100);
      assert.equal(p.turns.length, 1);
      assert.doesNotMatch(p.held(), shows);
      assert.equal(editor(p.container).textContent, "");
      assert.deepEqual(storedDrafts(), []);
      await p.endWork();
      if (reading) assert.match(p.held(), shows, "a file that was not read yet is not lost");
    } finally {
      await p.close();
    }
  });
}

/** Open chat "a" with a tag, a file and a comment in its draft, then ask to edit its message. */
async function openRewind(result: unknown = { files_restored: false }) {
  const p = await renderDraft("model tags", "chat=a");
  const posts: string[] = [];
  const committed = Promise.withResolvers<unknown>();
  const answers = answer;
  let uploads = 0;
  answer = (url, init) => {
    const { pathname } = new URL(url, "https://example.test");
    if (pathname.endsWith("/conversations/a/rewind")) {
      if (init?.method !== "POST") return { conversation: true, files: false };
      posts.push(String(init.body));
      return committed.promise;
    }
    if (pathname.endsWith("/agent/media") && init?.method === "POST")
      return { id: `file-${++uploads}`, name: "any.png", kind: "image" };
    return answers(url, init);
  };
  await pick(p.container, new File([new Uint8Array(3)], "own.png", { type: "image/png" }));
  await DRAFT_CONTENT["a line comment"]!.put(p.container);
  await wait(100);
  await press("Edit from here", p.container);
  await wait(50);
  return {
    ...p,
    posts,
    commit: async () => {
      committed.resolve(result);
      await wait(100);
    },
  };
}

void test("a rewind adds the message after the draft, and the send is a normal new turn", async () => {
  const p = await openRewind();
  try {
    await press("Cancel");
    await wait(50);
    assert.deepEqual(p.posts, []);
    assert.match(p.container.textContent ?? "", /ready a/);
    await press("Edit from here", p.container);
    await wait(50);
    await press("Revert and keep changes");
    await wait(50);
    assert.match(p.container.textContent ?? "", /ready a/, "the turns stay until the server answers");
    assert.match(p.container.textContent ?? "", /Rewinding conversation/);
    await p.commit();
    assert.deepEqual(p.posts.map((b) => JSON.parse(b)), [{ user_turns: 0, restore_files: false }]);
    assert.doesNotMatch(p.container.textContent ?? "", /ready a|Rewinding conversation/);
    assert.match(editor(p.container).textContent ?? "", /Model One.*hello a$/);
    assert.match(p.held(), /own\.png/);
    assert.match(p.held(), /Rename it/);
    await send(p.container);
    await wait(100);
    assert.equal(p.turns.length, 1);
    const turn = JSON.parse(p.turns[0]!) as Record<string, unknown>;
    assert.equal(turn.edit_user_text ?? null, null, "the server already took the turn out");
    assert.equal(turn.conversation_id, "a");
    assert.match(String(turn.user_message), /Model One[^]*hello a[^]*Rename it/);
    assert.deepEqual(turn.media_ids, ["file-1"]);
    assert.equal(editor(p.container).textContent, "");
    assert.deepEqual(storedDrafts(), []);
  } finally {
    await p.close();
  }
});

void test("a chat switch during a rewind mixes no draft", async () => {
  const p = await openRewind();
  const open = async (id: string) => {
    await p.show(`chat=${id}`);
    await wait(100);
  };
  try {
    await press("Revert and keep changes");
    await open("b");
    assert.doesNotMatch(p.container.textContent ?? "", /Rewinding conversation/);
    await type(p.container, "only b");
    await p.commit();
    assert.equal(editor(p.container).textContent, "only b");
    assert.doesNotMatch(p.held(), /hello a|own\.png|Model One/);
    assert.match(p.container.textContent ?? "", /ready b/);
    await open("a");
    assert.match(editor(p.container).textContent ?? "", /Model One.*hello a$/);
    assert.match(p.held(), /own\.png/);
    assert.equal(p.turns.length, 0);
    await open("b");
    assert.equal(editor(p.container).textContent, "only b");
  } finally {
    await p.close();
  }
});

const deleteOwnAccount = async () => {
  await press("Delete account");
  await wait(50);
  const field = document.querySelector<HTMLInputElement>("#delete-confirm")!;
  const setValue = Object.getOwnPropertyDescriptor(
    dom.window.HTMLInputElement.prototype,
    "value",
  )!.set!;
  await React.act(async () => {
    setValue.call(field, "DELETE");
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await press("Delete my account");
};

/** The answers of next-auth to a sign-out that does not work. */
const failedSignOuts = {
  "that finds no network": () => undefined,
  "that the server refuses": () => ({ url: "https://example.test/login?error=MissingCSRF#out" }),
};
for (const [how, signOutAnswer] of Object.entries(failedSignOuts)) {
  void test(`a sign-out ${how} keeps the drafts and the next ones`, async (t) => {
    const failed = t.mock.method(toast, "error", () => "id");
    storeDraft("before");
    answer = (url, init) => {
      if (url.includes("/api/auth/csrf")) return { csrfToken: "t" };
      if (url.includes("/api/auth/signout")) return signOutAnswer();
      if (url.includes("/api/auth/session"))
        return { user: { name: "Test User", email: "t@example.test" }, expires: "2099-01-01" };
      return savedChat(url, init);
    };
    const { container, root } = await renderChat("chat=a", <AccountMenu key="menu" />);
    try {
      await wait(300);
      await press("Account menu");
      await wait(50);
      await press("Log out");
      await wait(100);
      assert.equal(editor(container).textContent, "before");
      assert.match(storedTexts(), /before/);
      await type(container, "typed after");
      await wait(50);
      assert.match(storedTexts(), /typed after/);
      assert.equal(failed.mock.callCount(), 1, "the user hears that it failed");
    } finally {
      await React.act(async () => root.unmount());
      pageErrors.length = 0;
      localStorage.clear();
      answer = () => undefined;
    }
  });
}

for (const [how, signOutAnswer] of Object.entries(failedSignOuts)) {
  void test(`an account delete with a sign-out ${how} does not say that the delete failed`, async (t) => {
    const failed = t.mock.method(toast, "error", () => "id");
    storeDraft("secret of a");
    answer = (url, init) => {
      if (url.endsWith("/account/delete")) return {};
      if (url.includes("/api/auth/csrf")) return { csrfToken: "t" };
      if (url.includes("/api/auth/signout")) return signOutAnswer();
      return savedChat(url, init);
    };
    const { root } = await renderChat("chat=a", <PrivacyTab key="privacy" />);
    try {
      await wait(300);
      await deleteOwnAccount();
      await wait(100);
      assert.deepEqual(
        failed.mock.calls.map((call) => call.arguments[0]),
        ["Could not log out. Try again."],
      );
      assert.deepEqual(storedDrafts(), [], "the deleted account leaves no draft");
    } finally {
      await React.act(async () => root.unmount());
      pageErrors.length = 0;
      localStorage.clear();
      answer = () => undefined;
    }
  });
}

for (const [name, extra, signOut] of [
  [
    "the account menu",
    <AccountMenu key="menu" />,
    async () => {
      await press("Account menu");
      await wait(50);
      await press("Log out");
    },
  ],
  [
    "the search palette",
    <GlobalSearch key="search" />,
    async () => {
      await React.act(async () => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true }));
      });
      await wait(50);
      const row = document.getElementById("global-search-action-sign-out");
      await React.act(async () => row!.click());
    },
  ],
  ["the account delete", <PrivacyTab key="privacy" />, deleteOwnAccount],
  ["a missing account", null, async () => React.act(async () => announceAccountMissing())],
] as const) {
  void test(`a sign-out by ${name} clears the drafts`, async () => {
    storeDraft("secret of a");
    answer = (url, init) => {
      if (url.endsWith("/account/delete")) return {};
      if (url.includes("/api/auth/csrf")) return { csrfToken: "t" };
      if (url.includes("/api/auth/signout")) return { url: "https://example.test/chat#out" };
      return savedChat(url, init);
    };
    const { container, root } = await renderChat("chat=a", [<Probe key="probe" />, extra]);
    try {
      await wait(300);
      assert.equal(editor(container).textContent, "secret of a");
      await React.act(async () => wizard.addLineComment({ path: "x.py", line: 1, text: "c" }));
      assert.equal(storedDrafts().length, 1);
      await signOut();
      await wait(100);
      assert.equal(editor(container).textContent, "", "the open page shows no draft");
      assert.deepEqual(wizard.lineComments, []);
      assert.deepEqual(storedDrafts(), []);
      await type(container, "late");
      await wait(50);
      assert.deepEqual(storedDrafts(), [], "a late write stores nothing");
    } finally {
      await React.act(async () => root.unmount());
      pageErrors.length = 0;
      localStorage.clear();
      answer = () => undefined;
    }
  });
}
// The real panel: a rewind to the second of two equal messages, which has a file.
void test("a rewind takes out the turns from its message on and gives back the file", async () => {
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
  const asked: unknown[] = [];
  answer = (url, init) => {
    const { pathname } = new URL(url);
    if (typeof init?.body === "string" && init.body.includes('"user_message"'))
      turns.push(JSON.parse(init.body) as Record<string, unknown>);
    if (pathname.endsWith("/conversations/chat-1/rewind")) {
      asked.push([init?.method ?? "GET", init?.body ? JSON.parse(String(init.body)) : new URL(url).search]);
      return init?.method === "POST" ? { files_restored: true } : { conversation: true, files: true };
    }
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
    ...chatPane().querySelectorAll<HTMLElement>('[aria-label="Edit from here"]'),
  ];
  try {
    await wait(800);
    assert.equal(rewinds().length, 2);
    await click(rewinds()[1]);
    assert.match(text(), /second answer/, "the question changes nothing");
    await press("Revert files too");
    await wait(100);
    assert.deepEqual(asked, [
      ["GET", "?user_turns=1"],
      ["POST", { user_turns: 1, restore_files: true }],
    ]);
    assert.equal(editor().textContent, "fix it");
    assert.match(text(), /first answer/);
    assert.doesNotMatch(text(), /second answer/);
    assert.equal(turns.length, 0, "the rewind itself sends nothing");

    await click(chatPane().querySelector<HTMLElement>('form button[type="submit"]'));
    await wait(100);
    assert.deepEqual(
      turns.map((t) => [t.user_message, t.edit_user_text ?? null, t.media_ids]),
      [["fix it", null, ["shot"]]],
    );
    assert.equal(editor().textContent, "");
  } finally {
    await React.act(async () => root.unmount());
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

void test("the Mac chat offers Auto by the plan of the chat's own CLI account", async () => {
  const appWindow = dom.window as unknown as { __APP_ENV__?: unknown };
  const storage = dom.window.localStorage;
  const quota = (used_percent: number) => ({
    status: "ok",
    windows: [{ window: "5h", used_percent, resets_at: "2099-01-01T00:00:00Z" }],
  });
  const row = (id: string) => ({ id, name: id, default: id === "b", paused: false });
  const cliModel = {
    value: "claude-code/m",
    label: "m",
    provider: "claude-code",
    reasoning_efforts: [],
    capabilities: ["auto_review"],
  };
  let plans: [number, number] = [0, 0];
  answer = (url) => {
    const { pathname } = new URL(url);
    if (pathname.endsWith("/local/host-cli/models")) return { models: [cliModel], signed_out: [] };
    if (pathname.endsWith("/local/host-cli/accounts"))
      return { accounts: { "claude-code": [row("first"), row("b")] }, chat: {} };
    if (pathname.endsWith("/local/cli-usage"))
      return {
        clis: [
          {
            cli: "claude",
            quota: quota(plans[0]),
            accounts: [{ id: "b", name: "b", quota: quota(plans[1]) }],
          },
        ],
      };
    return undefined;
  };
  appWindow.__APP_ENV__ = { localMode: true };
  storage.setItem("app.prefs.agent.trust-mode", JSON.stringify("auto"));
  const { useLocalCliUsage } = await import("@/features/local-usage/hooks/use-local-cli-usage");
  const UsageTab = () => (useLocalCliUsage(), null);
  try {
    for (const [first, added, expected] of [
      [100, 10, CHAT_MODE_LABEL.auto()],
      [10, 100, "Supervised"],
    ] as const) {
      plans = [first, added];
      const { container, root } = await renderChat();
      const usageRoot = createRoot(document.createElement("div"));
      try {
        await React.act(async () => usageRoot.render(<UsageTab />));
        assert.equal(await shownMode(container, 800), expected, `first ${first}, b ${added}`);
      } finally {
        await React.act(async () => {
          root.unmount();
          usageRoot.unmount();
        });
      }
    }
  } finally {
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
  const { container, root, show: goTo } = await renderChat();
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
  const { container, root, show: goTo } = await renderChat();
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

/** A chat of finished turns, and a send whose reply the test streams. */
function streamedChat(messages: unknown[]) {
  localStorage.clear();
  const encoder = new TextEncoder();
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  answer = (url, init) => {
    if (url.endsWith("/optimizations/generalist-agent"))
      return new Response(new ReadableStream({ start: (c) => void (stream = c) }), {
        headers: { "Content-Type": "text/event-stream" },
      });
    const reply = savedChat(url, init);
    return reply && "messages" in (reply as object) ? { ...(reply as object), messages } : reply;
  };
  return async (event: string, data: unknown) => {
    await React.act(async () =>
      stream.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)),
    );
    await wait(80);
  };
}

// A long chat draws hundreds of rows, so a key press or a streamed token must leave its finished turns alone.
void test("a key press and a reply chunk draw no finished turn again", async () => {
  const at = "2026-12-06T10:00:00Z";
  const call = (id: string, tool: string, payload: unknown = { arguments: { command: "ls" } }) => ({
    id,
    tool,
    reason: "",
    status: "done",
    startedAt: 1,
    endedAt: 2,
    payload,
  });
  const messages = [
    { role: "user", content: "first", created_at: at },
    {
      role: "assistant",
      // A link reads the chat's file links, which come from its messages.
      content: "one [notes](notes.md)",
      model: "openai/one",
      tool_calls: [
        call("c1", "Bash"),
        call("c2", "Task", { kind: "subagent", arguments: { description: "look" } }),
        call("c3", "Read", { parentId: "c2", arguments: { file_path: "a.py" } }),
      ],
      created_at: at,
    },
    { role: "user", content: "second", created_at: at },
    // The model changed here, and its question got an answer.
    {
      role: "assistant",
      content: "",
      model: "openai/two",
      tool_calls: [
        call("c4", "ask_user", {
          result: { questions: [{ question: "Which?", options: [{ label: "Red" }, { label: "Blue" }] }] },
        }),
      ],
      created_at: at,
    },
    { role: "user", content: "Red", created_at: at },
    { role: "assistant", content: "three", model: "openai/two", created_at: at },
  ];
  const emit = streamedChat(messages);
  const { container, root } = await renderChat("chat=a");
  const turns = () => [...container.querySelectorAll("[data-user-message]")];
  try {
    await wait(800);
    assert.equal(turns().length, 3);
    assert.match(turns()[2]!.textContent ?? "", /Which\?/, "the answered question shows");
    let before = turns().map(drawnProps);
    await type(container, "h");
    await wait(50);
    assert.deepEqual(turns().map((turn, i) => drawnSince(turn, before[i]!)), [[], [], []], "a key press");

    await send(container);
    await wait(100);
    await emit("message_patch", { chunk: "Hel" });
    assert.equal(turns().length, 4);
    before = turns().map(drawnProps);
    await emit("message_patch", { chunk: "lo there" });
    assert.match(turns()[3]!.textContent ?? "", /Hello there/, "the reply shows the chunk");
    assert.deepEqual(
      turns().slice(0, 3).map((turn, i) => drawnSince(turn, before[i]!)),
      [[], [], []],
      "a reply chunk",
    );

    before = turns().map(drawnProps);
    await emit("tool_start", { id: "c9", tool: "Bash", reason: "", arguments: { command: "ls" } });
    assert.notDeepEqual(drawnSince(turns()[3]!, before[3]!), [], "the live turn shows its call");
    assert.deepEqual(
      turns().slice(0, 3).map((turn, i) => drawnSince(turn, before[i]!)),
      [[], [], []],
      "a new tool call",
    );
  } finally {
    await React.act(async () => root.unmount());
    answer = () => undefined;
  }
});

void test("the finished turns follow the chat while a new turn runs", async () => {
  const at = "2026-12-06T10:00:00Z";
  const ask = {
    id: "c1",
    tool: "ask_user",
    reason: "",
    status: "done",
    startedAt: 1,
    endedAt: 2,
    payload: { result: { questions: [{ question: "Which?", options: [{ label: "Red" }, { label: "Blue" }] }] } },
  };
  const plan = "# Paint it\n\nUse the red paint.";
  const emit = streamedChat([
    { role: "user", content: "first", created_at: at },
    { role: "assistant", content: "", model: "openai/one", tool_calls: [ask], created_at: at },
    { role: "user", content: "Red", created_at: at },
    { role: "assistant", content: plan, plan, proposed_plan: true, model: "openai/two", created_at: at },
  ]);
  const { container, root } = await renderChat("chat=a");
  const turn = (index: number) =>
    container.querySelectorAll("[data-user-message]")[index]?.textContent ?? "";
  try {
    await wait(800);
    assert.match(turn(1), /one.*two/);
    assert.match(turn(1), /Which\?/, "the answered question shows as its card");
    assert.match(turn(1), /Run this plan/);

    // Only the chat's last message offers to run its plan.
    await type(container, "wait");
    await send(container);
    await wait(100);
    await emit("tool_start", { id: "c9", tool: "delete_job", reason: "", arguments: { id: "j" } });
    assert.doesNotMatch(turn(1), /Run this plan/);
    assert.match(turn(1), /Which\?/);

    const waits = () => container.querySelector("[data-option]") !== null;
    assert.equal(waits(), false);
    await emit("pending_approval", { id: "c9", tool: "delete_job", arguments: { id: "j" } });
    assert.equal(waits(), true, `the approval shows: ${turn(2)}`);
    await emit("approval_resolved", { id: "c9", tool: "delete_job", approved: true });
    assert.equal(waits(), false, "the approval goes");

    // The connection drops and the reply starts again.
    await emit("message_patch", { chunk: "half" });
    assert.match(turn(2), /half/);
    await emit("message_reset", {});
    await emit("message_patch", { chunk: "whole reply" });
    assert.match(turn(2), /whole reply/);
    assert.doesNotMatch(turn(2), /half/);
  } finally {
    await React.act(async () => root.unmount());
    answer = () => undefined;
  }
});
