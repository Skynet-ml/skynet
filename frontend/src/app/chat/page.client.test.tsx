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
  const body = answer(String(input), init);
  if (body === undefined) throw new TypeError("offline");
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";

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

for (const kind of [undefined, ...Object.keys(DRAFT_CONTENT)]) {
  void test(`a fork from the first message, into a new chat's draft with ${kind ?? "nothing"}`, async () => {
    const p = await renderDraft(kind);
    try {
      await p.show("chat=a");
      await wait(100);
      const fork = p.container.querySelector<HTMLElement>('button[aria-label="Fork from here"]');
      assert.ok(fork, "the first message has a fork button");
      await React.act(async () => fork.click());
      await wait(50);
      assert.doesNotMatch(p.container.textContent ?? "", /ready a/, "the new chat is open");
      await p.endWork();
      if (!kind) assert.match(p.held(), /hello a/, "an empty draft takes the forked message");
      else {
        assert.doesNotMatch(p.held(), /hello a/, "the forked text stays out");
        assert.match(p.held(), DRAFT_CONTENT[kind]!.shows, "the draft keeps what it had");
      }
    } finally {
      await p.close();
    }
  });
}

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

/** Open chat "a" with a tag, a file and a comment in its draft, then rewind it to its message. */
async function openRewind() {
  const p = await renderDraft("model tags", "chat=a");
  const deleted: string[] = [];
  const answers = answer;
  let uploads = 0;
  answer = (url, init) => {
    const { pathname } = new URL(url, "https://example.test");
    if (init?.method === "DELETE") deleted.push(pathname);
    if (pathname.endsWith("/agent/media") && init?.method === "POST")
      return { id: `file-${++uploads}`, name: "any.png", kind: "image" };
    return answers(url, init);
  };
  await pick(p.container, new File([new Uint8Array(3)], "own.png", { type: "image/png" }));
  await DRAFT_CONTENT["a line comment"]!.put(p.container);
  await wait(100);
  const own = { stored: storedTexts(), comments: JSON.stringify(wizard.lineComments) };
  assert.match(own.stored, /@Model One/);
  await press("Rewind to here", p.container);
  await wait(50);
  assert.match(editor(p.container).textContent ?? "", /^hello a.*Model One/);
  assert.match(p.held(), /own\.png/);
  assert.match(p.held(), /Rename it/);
  return {
    ...p,
    rewound: () => /Undo rewind/.test(p.container.textContent ?? ""),
    /** The draft of "a" is on screen and stored as it was before the rewind. */
    checkOwn: () => {
      assert.match(editor(p.container).textContent ?? "", /Model One/);
      assert.match(p.held(), /own\.png/);
      assert.doesNotMatch(editor(p.container).textContent ?? "", /hello a/);
      assert.equal(JSON.stringify(wizard.lineComments), own.comments);
      assert.equal(storedTexts(), own.stored);
      assert.deepEqual(deleted, [], "the draft's file stays");
      assert.equal(p.turns.length, 0);
    },
  };
}

void test("Undo of a rewind leaves the chat's draft as it was", async () => {
  const p = await openRewind();
  try {
    assert.ok(p.rewound());
    const undo = [...p.container.querySelectorAll("button")].find(
      (b) => b.textContent === "Undo rewind",
    );
    await React.act(async () => undo!.click());
    await wait(100);
    assert.ok(!p.rewound());
    p.checkOwn();
  } finally {
    await p.close();
  }
});

void test("a send after a rewind replaces the message and takes the draft with it", async () => {
  const p = await openRewind();
  try {
    await type(p.container, " edited");
    await pick(p.container, new File([new Uint8Array(3)], "new.png", { type: "image/png" }));
    await wait(100);
    await send(p.container);
    await wait(100);
    assert.equal(p.turns.length, 1);
    const turn = JSON.parse(p.turns[0]!) as Record<string, unknown>;
    assert.equal(turn.edit_user_text, "hello a");
    assert.match(String(turn.user_message), /^hello a[^]*Model One[^]*edited[^]*Rename it/);
    assert.match(p.turns[0]!, /openai\/one/);
    assert.deepEqual(turn.media_ids, ["file-1", "file-2"]);
    assert.ok(!p.rewound());
    assert.equal(editor(p.container).textContent, "");
    assert.deepEqual(storedDrafts(), []);
  } finally {
    await p.close();
  }
});

for (const changed of [false, true]) {
  void test(`a chat switch during a rewind mixes no draft, ${changed ? "changed" : "same"} text`, async () => {
    const p = await openRewind();
    const open = async (id: string) => {
      await p.show(`chat=${id}`);
      await wait(100);
    };
    try {
      if (changed) await type(p.container, " edited");
      await open("b");
      assert.ok(!p.rewound(), "b opens with no rewind");
      assert.equal(editor(p.container).textContent, "");
      assert.doesNotMatch(p.held(), /edited|hello a|own\.png|Rename it|Model One/);
      await type(p.container, "only b");
      await open("a");
      assert.ok(!p.rewound(), "the switch ended the rewind");
      if (changed) {
        assert.match(editor(p.container).textContent ?? "", /^hello a.*Model One.*edited/);
        assert.match(p.held(), /own\.png/);
        assert.match(p.held(), /Rename it/);
      } else {
        assert.match(editor(p.container).textContent ?? "", /Model One/);
        assert.doesNotMatch(editor(p.container).textContent ?? "", /hello a/);
        assert.match(p.held(), /own\.png/);
        assert.match(p.held(), /Rename it/);
      }
      assert.equal(p.turns.length, 0);
      await open("b");
      assert.equal(editor(p.container).textContent, "only b");
    } finally {
      await p.close();
    }
  });
}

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
