/*
 * Mounts the chat panel in jsdom as the Mac app, on a fake local engine, and uses the engine's own controls.
 * engine-panel.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, mock, test } from "node:test";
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
  HTMLIFrameElement: dom.window.HTMLIFrameElement,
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
  if (body === undefined) throw new TypeError("offline");
  if (body instanceof Response) return body;
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "http://api.test",
  localMode: true,
};

const { PAIRED_ENV, READ_ONLY_ENV } = await import("@/shared/lib/__fixtures__/paired-fetch");
const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { PathnameContext, SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { WizardStateProvider, GeneralistPanelProvider } = await import("@/features/agent-panel");
const { BalanceProvider, ByokKeysProvider } = await import("@/features/billing");
const { SettingsModalProvider, UserPrefsProvider } = await import(
  "@/features/settings"
);
const { openPaneTab, PANE_TAB_OPEN_EVENT } = await import("@/features/artifacts");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { msg } = await import("@/shared/lib/messages");
const { markPaneTabShown } = await import("@/features/artifacts/tabs/registry");
const { writePref } = await import("@/features/settings/lib/prefs");
const { ExperienceProvider } = await import("@/features/experience");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider, SessionProvider, ThemeProvider } = await import("@/shared/providers");
const { GeneralistPanel } = await import("@/features/agent-panel/components/GeneralistPanel");
const { chatModeFrom, useChatMode } = await import("../hooks/use-chat-mode");
const { deleteEngineChat, noteEngineChat } = await import("@/features/local-engine/chats");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { default: ChatPage } = await import("@/app/chat/page");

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
async function renderChat(search: string) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container, {
    onUncaughtError: (error) => pageErrors.push(error as Error),
  });
  const show = (link: string) =>
    React.act(async () =>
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

const at = "2026-12-06T10:00:00Z";
const codex = "codex-cli/gpt-test";
const row = (id: string) => ({
  id,
  title: `Chat ${id}`,
  pinned: false,
  archived_at: null,
  created_at: at,
  updated_at: at,
  workspace: {
    repo_provider: "local",
    repository: null,
    repo_path: "/work/app",
    repo_branch: null,
  },
});

interface Call {
  method: string;
  path: string;
  query: URLSearchParams;
  body: Record<string, unknown>;
}
let calls: Call[] = [];
let capabilities: string[] = [];
let efforts: string[] = [];
let acceptsAudio = false;
let tools: unknown[] = [];
/** More fields of the chat's last answer, and more models of the CLI list. */
let answerFields: object = {};
let moreModels: object[] = [];
/** The pane is not on this page, so the test answers for it. */
let pane = false;
const tabs: string[] = [];
const requests: Array<Record<string, unknown>> = [];
window.addEventListener(PANE_TAB_OPEN_EVENT, (event) => {
  if (!pane) return event.stopImmediatePropagation();
  tabs.push((event as CustomEvent<{ kind: string }>).detail.kind);
  requests.push((event as CustomEvent<Record<string, unknown>>).detail);
  markPaneTabShown();
});
const to = (path: string, method = "GET") =>
  calls.filter((c) => c.path.endsWith(path) && c.method === method);

/** The chat's update stream of the local engine. */
let updates: ReadableStreamDefaultController<Uint8Array> | undefined;
const emit = (...lines: unknown[]) =>
  updates!.enqueue(new TextEncoder().encode(lines.map((line) => `${JSON.stringify(line)}\n`).join("")));
/** What the engine knows of chat "a" after its last turn, which runs on `account` when that is not the one asked for. */
function engineSnapshot(account?: string) {
  const turn = to("/local/engine/turns", "POST").at(-1)!.body;
  const turnId = `turn-${String(turn.messageId)}`;
  const message = { turnId, createdAt: at, frames: [] };
  return {
    chat: { id: "a", folder: "/work/app", title: "Chat a", status: "running", model: { ...(turn.model as object), ...(account && { account }) } },
    activeTurnId: turnId,
    queued: [],
    checkpoints: [],
    hasEarlier: false,
    steer: null,
    steerFiles: null,
    messages: [{ ...message, id: turn.messageId, role: "user", text: turn.text }],
  };
}

const engineChat = {
  chat: { id: "a", folder: "/work/app", title: "Chat a", status: "idle", model: { account: "codex", model: "gpt-test" } },
  activeTurnId: null, queued: [], checkpoints: [], hasEarlier: false, steer: null, steerFiles: null, messages: [],
};

/** The answers of the engine methods that a test sets, by the end of the path. */
let results: Record<string, (args: unknown[]) => unknown> = {};
/** The local engine, for the calls that a turn makes. */
function engine(path: string, body: Record<string, unknown>): unknown {
  const own = Object.keys(results).find((end) => path.endsWith(end));
  if (own) {
    const result = results[own]!((body.args as unknown[]) ?? []);
    if (result instanceof Promise) return result.then((late) => ({ result: late }));
    return result instanceof Response ? result : { result };
  }
  const missing = () =>
    new Response(JSON.stringify({ code: "not_found", message: "no chat" }), { status: 404 });
  if (path.endsWith("/engine/turns")) return { chatId: "a" };
  if (path.endsWith("/threads/get"))
    return to("/local/engine/turns", "POST").length ? { result: engineSnapshot() } : missing();
  if (path.endsWith("/stream/open"))
    return new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          updates = controller;
        },
      }),
    );
  if (path.endsWith("/media/attachments")) return { result: [] };
  // No answer here would look like a stopped engine, and the page would load its lists again every two seconds.
  if (path.endsWith("/providers/list")) return { result: [] };
  return undefined;
}

let engineState = "ready";
const server: typeof answer = (url, init) => {
  const { pathname: path, searchParams: query } = new URL(url, "http://api.test");
  const method = init?.method ?? "GET";
  const body = typeof init?.body === "string" ? JSON.parse(init.body) : {};
  calls.push({ method, path, query, body });
  if (path.endsWith("/subagent-stop")) return { outcome: "cancelled" };
  if (method === "DELETE") return {};
  if (method === "POST" && path.startsWith("/local/engine/")) return engine(path, body);
  if (method !== "GET") return undefined;
  if (path === "/local/engine/status") return { state: engineState, on: true };
  const account = { id: "first", name: "First", default: true, paused: false };
  if (path === "/local/host-cli/accounts")
    return { accounts: { "codex-cli": [account] }, chat: {} };
  if (path === "/local/host-cli/models")
    return {
      models: [
        {
          value: codex,
          label: "GPT Test",
          provider: "codex-cli",
          provider_label: "Codex",
          supports_thinking: efforts.length > 0,
          reasoning_efforts: efforts,
          capabilities,
          acceptsAudio,
        },
        ...moreModels,
      ],
      signed_out: [],
    };
  if (path === "/local/host-cli/commands") return { label: "Codex", commands: [] };
  if (path === "/local/host-cli/hooks") return { hooks: [], failed: false };
  const id = /\/agent\/conversations\/([ab])$/.exec(path)?.[1];
  if (id)
    return {
      ...row(id),
      messages: [
        { role: "user", content: `hello ${id}`, created_at: at },
        { role: "assistant", content: `ready ${id}`, tool_calls: tools, created_at: at, ...answerFields },
      ],
    };
  if (path.endsWith("/branches"))
    return { git: true, current: "main", base: "main", branches: [{ name: "main", remote: false, current: true, default: true, worktree_path: null }], busy_chats: [] };
  if (path.endsWith("/agent/conversations")) return [row("a"), { ...row("b"), workspace: { ...row("b").workspace, repo_path: "/work/site" } }];
  if (path.endsWith("/wizard/setup-draft")) return { revision: 1, changed: true, draft: null };
  return undefined;
};

const wait = (ms: number) => React.act(async () => new Promise((r) => setTimeout(r, ms)));
const editor = (container: HTMLElement) =>
  container.querySelector<HTMLElement & { pmView: EditorView }>(".ProseMirror")!;
const buttons = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].filter(
    (b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === label,
  );
const press = (label: string) =>
  React.act(async () => {
    const button = buttons(label).at(-1);
    assert.ok(button, `the "${label}" button shows`);
    button.click();
  });

const mounted: Array<() => Promise<void>> = [];
afterEach(async () => {
  for (const unmount of mounted.splice(0)) await unmount();
  mock.restoreAll();
  // The next test opens chat "a" as a chat that the engine does not know yet.
  answer = server;
  results = { "/threads/delete": () => null };
  await deleteEngineChat("a");
  answer = () => undefined;
  results = {};
  answerFields = {};
  moreModels = [];
  localStorage.clear();
  document.body.replaceChildren();
});

/** Open chat "a", which runs Codex, and get the ways to use its composer. */
async function codexChat(caps: string[] = ["plan_mode"], toolCalls: unknown[] = [], link = "chat=a", stored: Record<string, string> = {}, model = codex) {
  localStorage.clear();
  for (const [key, value] of Object.entries(stored)) localStorage.setItem(key, value);
  writePref("composerModel", model);
  calls = [];
  capabilities = caps;
  tools = toolCalls;
  pane = true;
  tabs.length = 0;
  answer = server;
  const said: string[] = [];
  for (const kind of ["info", "error", "success"] as const)
    mock.method(toast, kind, (text: unknown) => (said.push(String(text)), 1));
  const { container, root, show } = await renderChat(link);
  mounted.push(async () => {
    await React.act(async () => root.unmount());
  });
  await wait(400);
  if (link === "chat=a") assert.match(container.textContent ?? "", /ready a/);
  assert.ok(to("/local/host-cli/commands").length, "the chat runs a CLI");
  /** Type a line as the user does, then press Send. */
  const send = async (text: string) => {
    await React.act(async () => {
      const view = editor(container).pmView;
      const insert = () => view.state.tr.insertText(text, 0, view.state.doc.content.size);
      if (!view.someProp("handleTextInput", (type) => type(view, 0, view.state.doc.content.size, text, insert))) view.dispatch(insert());
    });
    await React.act(async () => {
      const button = container.querySelector<HTMLButtonElement>('button[type="submit"]');
      assert.ok(button && !button.disabled, "Send is ready");
      button.click();
    });
    await wait(100);
  };
  const turns = () =>
    to("/local/engine/turns", "POST").map(({ body }) => ({
      user_message: body.text,
      interaction_mode: body.interactionMode,
      account: (body.model as { account: string }).account,
    }));
  return { container, show, said, send, turns };
}

const policy = (more: object) => ({ organization: "Example Org", lockedSettings: [], values: {}, limits: {}, ...more });
const summary = (id: string, permissionMode: string) =>
  ({ id, folder: "/work/app", title: id, status: "idle", model: { account: "codex", model: "gpt-test" }, permissionMode }) as never;

void test("a mode that the organization chose is for new chats: a chat that exists keeps its own", async () => {
  localStorage.clear();
  answer = server;
  results = {
    "/managedPolicy/get": () =>
      policy({ lockedSettings: ["defaultRuntimeMode"], values: { defaultRuntimeMode: "auto" }, limits: { maxRuntimeMode: "auto" } }),
  };
  noteEngineChat(summary("old", "approval-required"));
  noteEngineChat(summary("free", "full-access"));
  let view = null as unknown as ReturnType<typeof useChatMode>;
  function Mode({ chat }: { chat: string | null }) {
    view = useChatMode(chat);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  mounted.push(() => React.act(async () => root.unmount()));
  const show = (chat: string | null) =>
    React.act(async () => root.render(<UserPrefsProvider><Mode chat={chat} /></UserPrefsProvider>));
  await show(null);
  await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await wait(50);
  assert.equal(view.mode, "auto");
  assert.deepEqual(view.allowed, ["auto"]);
  await show("old");
  assert.equal(view.mode, "supervised");
  assert.deepEqual(view.allowed, ["supervised", "auto_accept_edits", "auto"]);
  await React.act(async () => view.setMode("auto_accept_edits"));
  assert.equal(view.mode, "auto_accept_edits");
  await show("free");
  assert.equal(view.mode, "auto", "the ceiling still holds, and the pick of the other chat stays there");
  await show(null);
  assert.equal(view.mode, "auto");
  await show("old");
  assert.equal(view.mode, "auto_accept_edits");
});

void test("a project's own mode is for its new chats, and the user's general mode stays", async () => {
  localStorage.clear();
  answer = server;
  let own = ["permissionMode"];
  results = {
    "/managedPolicy/get": () => policy({ organization: null }),
    "/projectRules/get": () => ({ rules: { permissionMode: "approval-required", accounts: {} }, own }),
  };
  noteEngineChat(summary("other", "full-access"));
  let view = null as unknown as ReturnType<typeof useChatMode>;
  function Mode({ chat, folder }: { chat: string | null; folder: string }) {
    view = useChatMode(chat, folder);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  mounted.push(() => React.act(async () => root.unmount()));
  const show = async (chat: string | null, folder = "/work/app") => {
    await React.act(async () => root.render(<UserPrefsProvider><Mode chat={chat} folder={folder} /></UserPrefsProvider>));
    await wait(50);
  };
  own = [];
  await show(null, "/work/plain");
  assert.equal(view.ofProject, false);
  await React.act(async () => view.setMode("auto"));
  own = ["permissionMode"];
  await show(null);
  assert.equal(view.pending, false);
  assert.equal(view.mode, "supervised");
  await React.act(async () => view.setMode("auto_accept_edits"));
  assert.equal(view.mode, "auto_accept_edits");
  await show("new-chat");
  assert.equal(view.mode, "supervised", "the engine does not tell this chat's mode yet, so the stricter one counts");
  await show(null);
  assert.equal(view.mode, "supervised", "the next new chat starts without the pick");
  await show("other");
  assert.equal(view.mode, chatModeFrom("full-access"), "a chat that exists keeps its own");
  own = [];
  await show(null, "/work/plain");
  assert.equal(view.mode, "auto");
});

void test("a project whose mode cannot be read stays pending until an answer comes", async () => {
  localStorage.clear();
  answer = server;
  let fails = true;
  let reads = 0;
  results = {
    "/managedPolicy/get": () => policy({ organization: null }),
    "/projectRules/get": () => {
      reads += 1;
      if (fails) throw new Error("no answer");
      return { rules: { permissionMode: "auto-accept-edits", accounts: {} }, own: ["permissionMode"] };
    },
  };
  let view = null as unknown as ReturnType<typeof useChatMode>;
  function Mode({ folder }: { folder: string | null }) {
    view = useChatMode(null, folder);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  mounted.push(() => React.act(async () => root.unmount()));
  const show = async (folder: string | null) => {
    await React.act(async () => root.render(<UserPrefsProvider><Mode folder={folder} /></UserPrefsProvider>));
    await wait(50);
  };
  await show(null);
  await React.act(async () => view.setMode("auto"));
  assert.equal(view.mode, "auto");
  await show("/work/app");
  assert.equal(reads, 1);
  // The panel sends "supervised" while this is pending: the general mode can be too free for the project.
  assert.equal(view.pending, true);
  fails = false;
  await React.act(async () => wait(2_200));
  assert.equal(reads, 2);
  assert.equal(view.pending, false);
  assert.equal(view.mode, chatModeFrom("auto-accept-edits"));
});

void test("the panel shows Supervised while the project's mode is not known", async () => {
  const waiting: Array<(rules: unknown) => void> = [];
  results = { "/projectRules/get": () => new Promise((done) => waiting.push(done)) };
  await codexChat(["plan_mode"], [], "chat=a", { "app.prefs.agent.trust-mode": JSON.stringify("full_access") });
  assert.equal(buttons("Permissions: Supervised").length, 1, "a message sent now runs as Supervised");
  await React.act(async () => waiting.forEach((tell) => tell({ rules: { accounts: {} }, own: [] })));
  await wait(50);
  assert.equal(buttons("Permissions: Full access").length, 1);
});

void test("a CLI that the organization refuses starts no turn, and the draft stays", async () => {
  results = { "/managedPolicy/get": () => policy({ limits: { allowedDrivers: ["claudeAgent"] } }) };
  const chat = await codexChat();
  await chat.send("fix it");
  assert.equal(chat.turns().length, 0);
  assert.deepEqual(chat.said, ["Example Org does not allow Codex."]);
  assert.match(editor(chat.container).textContent ?? "", /fix it/);
});

void test("the keys of the message box step the effort, and open the effort menu and the branch picker", async () => {
  efforts = ["low", "medium", "high"];
  setKeyRules(
    [
      ["composer.effort", "mod+shift+e"],
      ["composer.increaseEffort", "ctrl+shift+."],
      ["composer.decreaseEffort", "ctrl+shift+,"],
      ["composer.branch", "mod+shift+g"],
      ["modelPicker.toggle", "mod+shift+m"],
    ].map(([command, key]) => ({ command: command!, key: key! })),
  );
  // The branch picker is part of the row that a started chat hides by default.
  setDevicePrefs({ keepChatPlace: true });
  try {
    const chat = await codexChat(["plan_mode", "effort"]);
    await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
    await wait(50);
    const box = editor(chat.container);
    const key = (init: KeyboardEventInit, target: Element = box) =>
      React.act(async () => {
        target.dispatchEvent(new KeyboardEvent("keydown", { ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true, ...init }));
      });
    const effort = () => /GPT Test(.*)$/.exec(buttons("Choose a model")[0]?.textContent ?? "")?.[1];
    const up = () => key({ key: ">", code: "Period" });
    const down = () => key({ key: "<", code: "Comma" });
    await up();
    assert.equal(effort(), "Low");
    await up();
    await up();
    await up();
    assert.equal(effort(), "High", "it stops at the strongest level");
    await down();
    assert.equal(effort(), "Medium");
    await key({ key: ">", code: "Period", repeat: true });
    assert.equal(effort(), "Medium", "a held key steps once");
    const terminal = document.body.appendChild(document.createElement("div"));
    terminal.className = "xterm";
    await key({ key: ">", code: "Period" }, terminal);
    assert.equal(effort(), "Medium", "the terminal keeps its keys");
    await key({ key: "G", code: "KeyG" });
    await wait(50);
    assert.ok(document.querySelector('input[aria-label="Find or name a branch"]'), "the branch list shows");
    await key({ key: "Escape", code: "Escape", ctrlKey: false, shiftKey: false }, document.activeElement ?? box);
    await key({ key: "E", code: "KeyE" });
    await wait(50);
    assert.ok(document.querySelector('[role="slider"]'), "the effort slider shows");
    const models = () => buttons("Choose a model")[0]?.getAttribute("aria-expanded");
    await key({ key: "M", code: "KeyM" });
    await wait(50);
    assert.equal(models(), "false", "the key closes the open menu");
    await key({ key: "M", code: "KeyM" });
    await wait(50);
    assert.equal(models(), "true");
  } finally {
    setDevicePrefs({ keepChatPlace: false });
    setKeyRules(null);
    efforts = [];
  }
});

void test('"Try again" sends nothing to a CLI that the organization refuses', async () => {
  results = { "/managedPolicy/get": () => policy({ limits: { allowedDrivers: ["claudeAgent"] } }) };
  const chat = await codexChat(["plan_mode", "rollback"]);
  await press("Try again");
  assert.equal(chat.turns().length, 0);
  assert.deepEqual(chat.said, ["Example Org does not allow Codex."]);
});

void test("a plan, an answer and a tagged model start no turn of a CLI that the organization refuses", async (t) => {
  const refuses = (driver: string) => {
    results = { "/managedPolicy/get": () => policy({ limits: { allowedDrivers: [driver] } }) };
  };
  await t.test("Run this plan", async () => {
    refuses("claudeAgent");
    answerFields = { plan: "1. Fix it", proposed_plan: true };
    const chat = await codexChat();
    await wait(200);
    await press("Run this plan");
    await wait(100);
    assert.equal(chat.turns().length, 0);
    assert.deepEqual(chat.said, ["Example Org does not allow Codex."]);
  });
  answerFields = {};
  await t.test("an answer", async () => {
    refuses("claudeAgent");
    const options = [{ label: "Red" }, { label: "Blue" }];
    const chat = await codexChat(["plan_mode"], [
      { id: "ask-1", tool: "ask_user", status: "done", payload: { result: { questions: [{ question: "Which color?", options }] } } },
    ]);
    const red = [...chat.container.querySelectorAll<HTMLButtonElement>("[data-ask-option]")].find((b) => b.textContent?.includes("Red"));
    assert.ok(red, "the question shows");
    await React.act(async () => red.click());
    await wait(100);
    assert.equal(chat.turns().length, 0);
    assert.deepEqual(chat.said, ["Example Org does not allow Codex."]);
  });
  await t.test("a tagged model of another CLI", async () => {
    refuses("codex");
    moreModels = [{ value: "claude-code/opus-test", label: "Opus Test", provider: "claude-code", provider_label: "Claude Code", supports_thinking: false, reasoning_efforts: [], capabilities: [] }];
    const chat = await codexChat();
    await chat.send("ask @Opus Test for help");
    assert.equal(chat.turns().length, 0);
    assert.deepEqual(chat.said, ["Example Org does not allow Claude Code."]);
    assert.match(editor(chat.container).textContent ?? "", /Opus Test/);
    await chat.send("fix it");
    assert.equal(chat.turns().length, 1);
  });
});

void test("the find bar asks the engine for text in a drawn page, and marks that page", async () => {
  const asked: unknown[][] = [];
  results = {
    "/visuals/open": () => ({ kind: "html", title: "Sales", html: "<p>walrus</p>", height: 100, heights: [] }),
    "/threads/find": (args) => (asked.push(args), ["call-1"]),
  };
  const chat = await codexChat(["plan_mode"], [{ id: "call-1", tool: "show_chart", status: "done", payload: { visual: true } }]);
  await wait(50);
  // jsdom has no layout and no style sheet: the chat is in view, and its pane scrolls.
  const box = { top: 0, bottom: 20, left: 0, right: 50, width: 50, height: 20 };
  const rects = mock.method(dom.window.Element.prototype, "getClientRects", () => [box] as never);
  Object.assign(dom.window.Range.prototype, { getBoundingClientRect: () => box });
  for (const pane of chat.container.querySelectorAll<HTMLElement>("[class*=overflow-y-auto]")) pane.style.overflowY = "auto";
  await React.act(async () => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "f", code: "KeyF", ctrlKey: true, bubbles: true, cancelable: true }));
  });
  rects.mock.restore();
  const input = chat.container.querySelector<HTMLInputElement>("[role=search] input");
  assert.ok(input, "the find bar opens");
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, "walrus");
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await wait(600);
  assert.deepEqual(asked, [["a", "walrus"]]);
  assert.ok(chat.container.querySelector("[data-find-current] iframe"), "the page has the mark");
});

void test("an edit and a new answer show only when the engine's account can go back", async () => {
  let rollsBack = false;
  results = { "/providers/list": () => [{ account: "codex", installed: true, signIn: "signed_in", rollsBack }] };
  await codexChat(["plan_mode", "rollback"]);
  assert.equal(buttons("Try again").length, 0, "the engine's no wins over the CLI's own list");
  rollsBack = true;
  await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await wait(100);
  assert.ok(buttons("Try again").length);
});

void test("a pairing that only reads shows the chat, and the message box says why it takes no message", async () => {
  const env = (dom.window as unknown as { __APP_ENV__: object }).__APP_ENV__;
  results = { "/providers/list": () => [{ account: "codex", installed: true, signIn: "signed_in", rollsBack: true }] };
  for (const pairing of [PAIRED_ENV, READ_ONLY_ENV]) {
    Object.assign(dom.window, { __APP_ENV__: { ...env, ...pairing, apiUrl: "http://api.test" } });
    try {
      const { container } = await codexChat(["plan_mode", "rollback"]);
      await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
      await wait(100);
      const reads = pairing === READ_ONLY_ENV;
      assert.match(container.textContent ?? "", /ready a/);
      assert.equal(buttons("Try again").length > 0, !reads);
      assert.equal(container.innerHTML.includes(msg("phone_access.read_only.chat")), reads);
      assert.equal(editor(container).getAttribute("contenteditable") === "false", reads);
    } finally {
      Object.assign(dom.window, { __APP_ENV__: env });
    }
  }
});

void test("a pairing that only reads can run no plan and answer no question", async () => {
  const env = (dom.window as unknown as { __APP_ENV__: object }).__APP_ENV__;
  const options = [{ label: "Red" }, { label: "Blue" }];
  const question = { id: "ask-1", tool: "ask_user", status: "done", payload: { result: { questions: [{ question: "Which color?", options }] } } };
  try {
    for (const pairing of [PAIRED_ENV, READ_ONLY_ENV]) {
      Object.assign(dom.window, { __APP_ENV__: { ...env, ...pairing, apiUrl: "http://api.test" } });
      const on = async (find: () => HTMLButtonElement | undefined) => {
        await wait(200);
        const button = find();
        assert.ok(button, "the control shows");
        return button.matches(":enabled");
      };
      const reads = pairing === READ_ONLY_ENV;
      answerFields = { plan: "1. Fix it", proposed_plan: true };
      await codexChat();
      assert.equal(await on(() => buttons("Run this plan")[0]), !reads);
      answerFields = {};
      const { container } = await codexChat(["plan_mode"], [question]);
      assert.equal(await on(() => container.querySelector<HTMLButtonElement>("[data-ask-option]") ?? undefined), !reads);
    }
  } finally {
    answerFields = {};
    Object.assign(dom.window, { __APP_ENV__: env });
  }
});

void test("a call that draws a visual shows the visual under its row, outside the steps' fold", async () => {
  const opened: unknown[][] = [];
  results = { "/visuals/open": (args) => (opened.push(args), { kind: "html", title: "Sales", html: "<p>Sales</p>", height: 100, heights: [] }) };
  const call = { id: "call-1", tool: "show_chart", status: "done", payload: { visual: true } };
  const chat = await codexChat(["plan_mode"], [call, { ...call, id: "call-2", payload: {} }]);
  await wait(50);
  assert.deepEqual([...new Set(opened.map(([chatId, itemId]) => `${chatId} ${itemId}`))], ["a call-1"], "only the call with a visual asks the engine for one");
  const [frame, ...more] = chat.container.querySelectorAll("iframe");
  assert.ok(frame && !more.length, "the page shows with no click on the steps");
  // The user acts in the page, selects a text there, and cites it.
  Object.defineProperty(navigator, "userActivation", { configurable: true, value: { isActive: true } });
  frame.focus();
  const event = new window.MessageEvent("message", {
    data: {
      jsonrpc: "2.0",
      method: "t3/notifications/selection",
      params: { text: "Haifa 12", left: 10, right: 30, top: 60, bottom: 80, scrolled: false },
    },
  });
  Object.defineProperty(event, "source", { value: frame.contentWindow });
  await React.act(async () => void window.dispatchEvent(event));
  await press("Quote in message");
  assert.match(editor(chat.container).textContent ?? "", /Haifa 12/);
});

/** The answer of an engine watch: its first value, on a stream that stays open. */
const watched = (value: unknown) =>
  new Response(
    new ReadableStream({
      start: (controller) => controller.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`)),
    }),
  );
/** Open a Radix menu as the keyboard does; jsdom has no pointer events. */
const openMenu = (label: string) =>
  React.act(async () => {
    const button = buttons(label).at(-1);
    assert.ok(button, `the "${label}" button shows`);
    button.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
  });

void test("the header offers the next Git step of the chat's folder, and runs it", async () => {
  const status = {
    isRepository: true, hasRemote: true, branch: "feat", isDefaultBranch: false, files: [],
    remote: { hasUpstream: true, ahead: 0, behind: 2, aheadOfDefault: 0, pullRequest: null },
  };
  const pulled: unknown[][] = [];
  results = {
    "/git/watchRepositories": () => watched([{ path: "", name: "app", submodule: false, status }]),
    "/git/pull": (args) => (pulled.push(args), null),
  };
  await codexChat();
  await React.act(async () => noteEngineChat(summary("a", "full-access")));
  await wait(50);
  // The Details panel has the same step in its Git card, and the header is first.
  await React.act(async () => buttons("Pull")[0]!.click());
  await wait(50);
  assert.deepEqual(pulled, [["a"]]);
});

void test("the header moves the chat to the project of another chat", async () => {
  const moves: unknown[][] = [];
  results = {
    "/threads/moveToProject": (args) => (moves.push(args), "/work/site"),
    "/threads/get": () => ({ ...engineChat, chat: { ...(summary("a", "full-access") as object), folder: "/work/site" } }),
  };
  const chat = await codexChat();
  await React.act(async () => noteEngineChat(summary("a", "full-access")));
  await wait(50);
  const saved: unknown[] = [];
  answer = (url, init) => {
    if (init?.method === "PATCH") {
      saved.push(JSON.parse(String(init.body)));
      return { ...row("a"), workspace: { ...row("a").workspace, repo_path: "/work/site" } };
    }
    return server(url, init);
  };
  await openMenu("Move to project");
  const items = () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')];
  assert.deepEqual(items().map((item) => item.textContent), ["site", "Open folder…", "Work in another folder…", "No project"], "the chat's own project is not a choice");
  await React.act(async () => items()[0]!.click());
  await wait(50);
  assert.deepEqual(moves, [["a", "/work/site"]]);
  assert.match(JSON.stringify(saved), /\/work\/site/);
  assert.deepEqual(chat.said, ["Chat moved"]);
  results["/threads/moveToProject"] = () => new Response(JSON.stringify({ code: "refused", message: "raw text" }), { status: 409 });
  await openMenu("Move to project");
  await React.act(async () => items()[0]!.click());
  await wait(50);
  assert.equal(chat.said.at(-1), "Could not move the chat. Try again when the agent is idle.");
});

void test("the header moves the chat to any folder, and out of its project, without a change of the server's row", async () => {
  const moves: unknown[][] = [];
  const scratch = { ...(summary("a", "full-access") as object), folder: "/work/scratch/a", noProject: true };
  let now: object = { ...(summary("a", "full-access") as object), worktreePath: "/work/elsewhere" };
  results = {
    "/threads/moveToFolder": (args) => (moves.push(["moveToFolder", ...args]), "/work/elsewhere"),
    "/threads/leaveProject": (args) => (moves.push(["leaveProject", ...args]), "/work/scratch/a"),
    "/threads/get": () => ({ ...engineChat, chat: now }),
  };
  const chat = await codexChat();
  await React.act(async () => noteEngineChat(summary("a", "full-access")));
  await wait(50);
  let patches = 0;
  answer = (url, init) => {
    if (init?.method === "PATCH") patches += 1;
    return server(url, init);
  };
  const choose = async (label: string) => {
    await openMenu("Move to project");
    const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((each) => each.textContent === label);
    assert.ok(item, label);
    await React.act(async () => item.click());
    await wait(50);
  };
  const desktop = window.skynetDesktop;
  let picked: string | null = null;
  const readers = new Set<unknown>();
  const pickFolder = async (_start: unknown, reader: unknown) => (readers.add(reader), picked);
  window.skynetDesktop = { ...desktop, pickFolder } as never;
  try {
    await choose("Work in another folder…");
    assert.deepEqual(moves, [], "a closed folder window moves nothing");
    picked = "\\\\wsl.localhost\\Ubuntu\\home\\me\\app";
    await choose("Work in another folder…");
    assert.deepEqual(moves, [], "Windows cannot run the chat in a Linux folder");
    assert.deepEqual(chat.said, [msg("agent.workspace.linux_new_chat")]);
    picked = "/work/elsewhere";
    await choose("Work in another folder…");
    now = scratch;
    await choose("No project");
  } finally {
    window.skynetDesktop = desktop;
  }
  assert.deepEqual(moves, [["moveToFolder", "a", "/work/elsewhere"], ["leaveProject", "a"]]);
  assert.deepEqual([...readers], ["engine"]);
  assert.equal(patches, 0);
  assert.deepEqual(chat.said, [msg("agent.workspace.linux_new_chat"), "Chat moved", "Chat moved"]);
});

const member = (chatId: string, status: string) => ({
  chatId, relation: "subagent", title: chatId, sideChat: false, status, subagentId: null, cardId: null,
  startedAt: at, completedAt: null, wakesParent: false, archived: false, exists: true,
});
const link = { url: "https://git.example/team/app/pull/7", number: 7, title: "Fix" };
/** Chat "a" as the engine holds it: its agents, its pull requests and the changed lines of its last turn. */
async function panelChat(agents: unknown[], links: unknown[] | (() => Response), lines: number, openPanels = true) {
  const chat = await codexChat();
  setDevicePrefs({ openPanels } as never);
  tabs.length = 0;
  const saved = { turnId: "t1", createdAt: at };
  const state = { agents, links };
  results = {
    "/threads/family": () => ({ parent: null, members: state.agents }),
    "/pullRequests/watchLinks": () => (typeof links === "function" ? links() : watched(state.links)),
    "/threads/get": () => ({
      chat: summary("a", "full-access"), activeTurnId: null, queued: [], hasEarlier: false, steer: null, steerFiles: null, goal: null,
      messages: [{ ...saved, id: "m1", role: "assistant", text: "", frames: [{ event: "done", data: {} }] }],
      checkpoints: [{ id: "c1", scopeId: "s", turnId: "t1", turnNumber: 1, ready: true, files: [{ path: "a.py", kind: "modified", additions: lines, deletions: 0 }] }],
    }),
  };
  const update = (more: Partial<typeof state> = {}) =>
    React.act(async () => {
      Object.assign(state, more);
      noteEngineChat({ ...(summary("a", "full-access") as object), title: `a${Math.random()}` } as never);
    });
  await update();
  await wait(300);
  return { ...chat, update };
}

void test("a large change of a finished turn opens the changes one time, a small one opens nothing", async () => {
  const { update } = await panelChat([], [], 50);
  assert.deepEqual(tabs, ["changes"]);
  await update();
  await wait(200);
  assert.deepEqual(tabs, ["changes"], "the same turn opens nothing again");
  await mounted.pop()!();
  document.body.replaceChildren();
  await panelChat([], [], 49);
  assert.deepEqual(tabs, []);
});

void test("agents at work open before a pull request, and a new agent opens the closed pane again", async () => {
  const { update } = await panelChat([member("s1", "running")], [link], 90);
  assert.deepEqual(tabs, ["subagents"]);
  await update({ agents: [member("s1", "running"), member("s2", "running")] });
  await wait(200);
  assert.deepEqual(tabs, ["subagents", "subagents"]);
  await update({ agents: [member("s1", "completed"), member("s2", "completed")] });
  await wait(200);
  assert.deepEqual(tabs, ["subagents", "subagents", "pull-request"], "the pull request waits for the agents, and goes before the changes");
});

void test("more than one linked pull request opens their list", async () => {
  await panelChat([], [link, { ...link, url: "https://git.example/team/app/pull/8", number: 8 }], 10);
  assert.deepEqual(tabs, ["pull-requests"]);
});

void test("an open pull request tab follows the chat to its next pull request, also with the setting off", async () => {
  const at = (number: number, current: boolean) => ({ ...link, url: `https://git.example/team/app/pull/${number}`, number, current });
  let feed: ReadableStreamDefaultController<Uint8Array> | undefined;
  const send = async (...links: unknown[]) => {
    await React.act(async () => feed!.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value: links })}\n`)));
    await wait(200);
  };
  await panelChat([], () => new Response(new ReadableStream({ start: (controller) => void (feed = controller) })), 10);
  requests.length = 0;
  await send(at(1, true));
  assert.deepEqual(requests.splice(0), [{ kind: "pull-request", ref: at(1, true).url, preview: false }]);
  await send(at(1, false), at(2, true));
  assert.deepEqual(requests.splice(0), [{ kind: "pull-request", ref: at(2, true).url, preview: false, follows: at(1, true).url }]);
  await React.act(async () => setDevicePrefs({ openPanels: false } as never));
  await send(at(1, false), at(2, false), at(3, true));
  assert.deepEqual(requests.splice(0), [{ kind: "pull-request", ref: at(3, true).url, preview: false, follows: at(2, true).url }]);
  openPaneTab({ kind: "library", ref: null, preview: false });
  requests.length = 0;
  await send(at(3, false), at(4, true));
  assert.deepEqual(requests, [], "the user chose another tab");
});

void test("a tab that the user opened stays in front, and with the setting off nothing opens", async () => {
  const { update } = await panelChat([], [], 10);
  openPaneTab({ kind: "library", ref: null, preview: false });
  await update({ agents: [member("s1", "completed")] });
  await wait(200);
  assert.deepEqual(tabs, ["library"]);
  await mounted.pop()!();
  document.body.replaceChildren();
  await panelChat([member("s3", "running")], [link], 90, false);
  assert.deepEqual(tabs, []);
});

void test("the messages that wait in the engine show in the chat, and each control changes the engine's queue", async () => {
  const notes = '\n\n<skynet_context id="0123456789ab">\nNotes of the app\n</skynet_context>';
  let queued = [
    { turnId: "run-1", text: `first waiting${notes}`, held: false },
    { turnId: "run-2", text: "second waiting", held: false },
  ];
  const asked: unknown[][] = [];
  const does = (name: string, then: (turnId: string, text: string) => void) => ({
    [`/turns/${name}`]: (args: unknown[]) => (asked.push([name, ...args]), then(args[1] as string, args[2] as string), null),
  });
  const drop = (turnId: string) => void (queued = queued.filter((one) => one.turnId !== turnId));
  results = {
    "/threads/get": () => ({ ...engineChat, queued }),
    ...does("promoteQueued", drop),
    ...does("cancelQueued", drop),
    ...does("editQueued", (turnId, text) => void (queued = queued.map((one) => (one.turnId === turnId ? { ...one, text } : one)))),
    ...does("resumeQueue", () => void (queued = queued.map((one) => ({ ...one, held: false })))),
    ...does("resume", () => void (queued = queued.map((one) => ({ ...one, held: false })))),
  };
  const chat = await codexChat();
  const status = (value: string) =>
    React.act(async () => noteEngineChat({ ...(summary("a", "full-access") as object), status: value } as never));
  await status("running");
  await wait(50);
  const shown = () => chat.container.querySelector('[role="group"][aria-label="Pending messages"]')?.textContent ?? "";
  assert.match(shown(), /first waiting.*second waiting/);
  assert.doesNotMatch(shown(), /Notes of the app/);

  await press("Steer");
  assert.deepEqual(asked.splice(0), [["promoteQueued", "a", "run-2"]]);
  await wait(400);
  assert.doesNotMatch(shown(), /second waiting/);

  await press("Edit message");
  const box = chat.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="Edit message"]')!;
  assert.equal(box.value, "first waiting");
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")!.set!.call(box, "new words");
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await press("Save");
  assert.deepEqual(asked.splice(0), [["editQueued", "a", "run-1", `new words${notes}`]]);
  assert.match(shown(), /new words/);
  assert.equal(chat.container.querySelector('textarea[aria-label="Edit message"]'), null);

  queued = [{ turnId: "run-1", text: "new words", held: true }];
  await status("idle");
  await wait(50);
  assert.equal(buttons("Steer").length, 0, "no turn runs that the message could join");
  await press("Start a turn with this message");
  assert.deepEqual(asked.splice(0), [["resumeQueue", "a", "run-1"]]);
  queued = [{ turnId: "run-1", text: "new words", held: true }];
  await status("running");
  await status("idle");
  await wait(50);
  await press("Resume");
  assert.deepEqual(asked.splice(0), [["resume", "a"]]);
  assert.equal(buttons("Resume").length, 0);

  results["/turns/cancelQueued"] = () => new Response(JSON.stringify({ code: "refused", message: "run-1 raw" }), { status: 409 });
  await press("Delete");
  assert.equal(chat.said.at(-1), "Could not change the queue. Try again.");
  assert.match(shown(), /new words/, "a refused change leaves the message");
  Object.assign(results, does("cancelQueued", drop));
  await press("Delete");
  await wait(400);
  assert.deepEqual(asked, [["cancelQueued", "a", "run-1"]]);
  assert.equal(shown(), "");
});

void test("a changed edit of a queued message goes to the chat's draft when the message leaves the queue", async () => {
  const first = { turnId: "run-1", text: "first waiting", held: false };
  let queued = [first];
  results = { "/threads/get": () => ({ ...engineChat, queued }) };
  const chat = await codexChat();
  const kept = msg("agent.engine_queue.edit_kept" as never);
  const box = () => chat.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="Edit message"]');
  const draft = () => editor(chat.container).textContent;
  const status = (value: string) =>
    React.act(async () => noteEngineChat({ ...(summary("a", "full-access") as object), status: value } as never));
  /** Puts the message in the queue again and opens its edit, with new words when given. */
  const edit = async (words?: string) => {
    queued = [first];
    await status("idle");
    await status("running");
    await wait(50);
    await press("Edit message");
    if (words === undefined) return;
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")!.set!.call(box(), words);
      box()!.dispatchEvent(new Event("input", { bubbles: true }));
    });
  };
  const starts = async () => {
    queued = [];
    await status("idle");
    await wait(50);
  };

  await edit();
  await starts();
  assert.equal(box(), null);
  assert.equal(draft(), "", "an edit with no change only closes");

  results["/turns/cancelQueued"] = () => ((queued = []), null);
  await edit("not wanted");
  await press("Delete");
  await wait(400);
  assert.equal(box(), null);
  assert.equal(draft(), "", "the user removed the message");

  results["/turns/editQueued"] = () => ((queued = []), null);
  await edit("saved words");
  await press("Save");
  await wait(50);
  assert.equal(draft(), "", "the engine has the saved words");
  assert.ok(!chat.said.includes(kept));

  await edit("new words");
  await starts();
  assert.equal(box(), null);
  assert.equal(draft(), "new words");
  assert.equal(chat.said.at(-1), kept);

  // The message started before the engine got the change.
  results["/turns/editQueued"] = () => ((queued = []), new Response(JSON.stringify({ code: "refused", message: "x" }), { status: 409 }));
  await edit("late words");
  await press("Save");
  await wait(50);
  assert.equal(box(), null);
  assert.match(draft() ?? "", /late words.*new words/);
});

void test("an open edit of a queued message stays with its chat, also when the message starts while another chat shows", async () => {
  const first = { turnId: "run-9", text: "first waiting", held: false };
  let queued = [first];
  let hold: Promise<void> | null = null;
  results = {
    "/threads/get": async ([id]) => {
      if (id !== "a") return { ...engineChat, id: "b", queued: [] };
      await hold;
      return { ...engineChat, queued };
    },
  };
  const chat = await codexChat();
  const kept = msg("agent.engine_queue.edit_kept" as never);
  const box = () => chat.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="Edit message"]');
  const draft = () => editor(chat.container).textContent;
  const go = async (id: string) => {
    await chat.show(`chat=${id}`);
    await wait(400);
  };
  const type = (words: string) =>
    React.act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")!.set!.call(box(), words);
      box()!.dispatchEvent(new Event("input", { bubbles: true }));
    });
  await React.act(async () => noteEngineChat({ ...(summary("a", "full-access") as object), status: "running" } as never));
  await wait(50);
  await press("Edit message");
  await type("new words");

  await go("b");
  assert.equal(box(), null, "the other chat does not show the edit");
  let answerNow = () => {};
  hold = new Promise((done) => (answerNow = done));
  await go("a");
  assert.ok(!chat.said.includes(kept), "a queue that is not read yet did not lose the message");
  await React.act(async () => answerNow());
  await wait(50);
  assert.equal(box()?.value, "new words");
  assert.equal(draft(), "");

  await go("b");
  queued = [];
  await wait(50);
  assert.equal(draft(), "", "the other chat's draft stays its own");
  await go("a");
  assert.equal(box(), null);
  assert.equal(draft(), "new words");
  assert.equal(chat.said.filter((text) => text === kept).length, 1);
  await go("b");
  assert.equal(draft(), "");
  await go("a");
  assert.equal(draft(), "new words");
  assert.equal(chat.said.filter((text) => text === kept).length, 1, "one time only");
});

void test("a long queue folds, shows its images, and answers the keys for its first and last message", async () => {
  const image = { id: "file-1", name: "plan.png", mimeType: "image/png" };
  const queued = ["one", "two", "three", "four"].map((text, at) => ({
    turnId: `run-${at + 1}`,
    text,
    held: true,
    ...(at === 0 ? { files: [image, { id: "file-2", name: "notes.txt", mimeType: "text/plain" }] } : {}),
  }));
  const asked: unknown[][] = [];
  let answer = () => {};
  results = {
    "/threads/get": () => ({ ...engineChat, queued }),
    "/media/readAttachment": () => ({ mimeType: "image/png", base64: btoa("png") }),
    "/turns/resumeQueue": (args) => (asked.push(args), new Promise((done) => (answer = () => done(null)))),
  };
  const chat = await codexChat();
  await React.act(async () => noteEngineChat({ ...(summary("a", "full-access") as object), status: "idle" } as never));
  await wait(50);
  const shown = () => chat.container.querySelector('[role="group"][aria-label="Pending messages"]')?.textContent ?? "";
  assert.match(shown(), /\[notes\.txt\] one.*two/);
  assert.doesNotMatch(shown(), /three|four|plan\.png/);
  assert.equal(buttons("Preview plan.png").length, 1);
  assert.deepEqual(to("/media/readAttachment", "POST").map(({ body }) => body.args), [[image]]);

  await press("Show all 4 queued");
  assert.match(shown(), /three.*four/);
  await press("Show fewer");
  assert.doesNotMatch(shown(), /three/);

  setKeyRules([
    { command: "thread.steerQueuedMessage", key: "mod+shift+enter" }, // gitleaks:allow
    { command: "thread.editQueuedMessage", key: "alt+arrowup", condition: { type: "identifier", name: "composerFocus" } },
  ]);
  const box = chat.container.querySelector<HTMLElement>('[contenteditable="true"]')!;
  const key = async (init: KeyboardEventInit) => {
    const event = new window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
    await React.act(async () => void box.dispatchEvent(event));
    return event.defaultPrevented;
  };
  const steer = { key: "Enter", code: "Enter", shiftKey: true, ctrlKey: true };
  try {
    assert.equal(await key(steer), true);
    assert.equal(await key(steer), true, "the key does not send the draft while the first answer is open");
    assert.deepEqual(asked, [["a", "run-1"]]);
    assert.equal(buttons("Start a turn with this message")[0]!.disabled, true);
    await React.act(async () => answer());
    await wait(50);
    await key({ key: "ArrowUp", code: "ArrowUp", altKey: true });
    assert.equal(chat.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="Edit message"]')?.value, "four");
    assert.match(shown(), /three.*four/, "the message that is edited is in view");
  } finally {
    setKeyRules(null);
  }
});

void test("dictation gets the words of the open chat's project", async () => {
  results = { "/voiceWords/list": () => [] };
  await codexChat();
  const folders = calls.filter(({ path }) => path.endsWith("/voiceWords/list")).map(({ body }) => (body.args as unknown[])[0]);
  assert.ok(folders.includes("/work/app"), JSON.stringify(folders));
});

void test("a recording goes with the message only when the setting is on and the model takes audio", async () => {
  const stopped = { stop() {} };
  let recorder: Recorder | undefined;
  class Recorder {
    static isTypeSupported = (type: string) => type === "audio/mp4";
    state = "inactive";
    mimeType = "audio/mp4";
    ondataavailable?: (event: { data: Blob }) => void;
    onstop?: () => void;
    constructor() {
      recorder = this;
    }
    start() {
      this.state = "recording";
      this.ondataavailable!({ data: new Blob(["my voice"]) });
    }
    stop() {
      this.state = "inactive";
      this.onstop?.();
    }
  }
  Object.assign(globalThis, { MediaRecorder: Recorder });
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      enumerateDevices: async () => [],
      getUserMedia: async () => ({ getTracks: () => [stopped] }),
    },
  });
  const uploads: File[] = [];
  const withMedia: typeof answer = (url, init) => {
    if (String(url).endsWith("/agent/media") && init?.method === "POST") {
      uploads.push((init.body as FormData).get("file") as File);
      return { id: "voice-1", name: "recording.m4a", kind: "audio" };
    }
    return server(url, init);
  };
  try {
    for (const [takes, setting] of [[false, true], [true, false], [true, true]] as const) {
      acceptsAudio = takes;
      recorder = undefined;
      const { container } = await codexChat();
      answer = withMedia;
      await React.act(async () => setDevicePrefs({ rawAudio: setting }));
      const raw = takes && setting;
      if (raw) {
        await press(msg("agent.composer.record"));
        await wait(20);
        assert.ok(recorder, "the take started with no speech model");
        await press(msg("agent.composer.record_finish"));
        await wait(50);
        assert.match(container.querySelector("form")!.innerHTML, /recording\.m4a/);
      } else if (buttons(msg("agent.composer.record")).length) {
        await press(msg("agent.composer.record"));
        await wait(20);
        assert.equal(Boolean(recorder), false, "a take for text needs the speech model first");
      }
      assert.deepEqual(uploads.map(({ name, type }) => [name, type]), raw ? [["recording.m4a", "audio/mp4"]] : []);
      await mounted.pop()!();
      mock.restoreAll();
    }
  } finally {
    acceptsAudio = false;
    Reflect.deleteProperty(globalThis, "MediaRecorder");
    Reflect.deleteProperty(navigator, "mediaDevices");
  }
});

void test("the project and the branch stay in the message box of a started chat only when the setting is on", async () => {
  const { container } = await codexChat();
  const shown = () => container.querySelector("form")!.textContent!.includes("app");
  assert.equal(shown(), false);
  await React.act(async () => setDevicePrefs({ keepChatPlace: true }));
  assert.equal(shown(), true);
  await React.act(async () => setDevicePrefs({ keepChatPlace: false }));
  assert.equal(shown(), false);
});

void test("a new chat asks the engine for its first model, and says when that is the fallback model", async () => {
  localStorage.clear();
  calls = [];
  answer = server;
  const usedUp = { account: "claudeAgent", resetsAt: null };
  results = {
    "/models/preferences": () => ({ favorites: [], defaultModel: null }),
    "/models/forNewChat": () => ({ model: { account: "codex", model: "gpt-test" }, usedUp }),
  };
  const asked = () => calls.filter(({ path }) => path.endsWith("/models/forNewChat")).map(({ body }) => body.args);
  const open = async (search: string) => {
    const { container, root } = await renderChat(search);
    mounted.push(async () => {
      await React.act(async () => root.unmount());
    });
    await wait(400);
    return container;
  };
  await open("chat=a");
  assert.deepEqual(asked(), [], "a chat with messages keeps its model");
  await mounted.pop()!();
  const container = await open("");
  assert.match(container.textContent ?? "", /This chat starts with GPT Test\. Claude Code is out of usage\./);
  assert.deepEqual(asked().at(-1), []);
});

void test("a stopped turn offers Resume, and a failed worktree setup offers to try it again", async () => {
  let recovery = { resumable: false, retryTurnId: null as string | null, queueHeld: false, connected: true };
  const asked: unknown[][] = [];
  results = {
    "/turns/recovery": () => recovery,
    "/turns/resume": (args) => (asked.push(["resume", ...args]), (recovery = { ...recovery, resumable: false }), null),
    "/turns/retrySetup": (args) => (asked.push(["retrySetup", ...args]), (recovery = { ...recovery, retryTurnId: null }), null),
  };
  const chat = await codexChat();
  const ends = async (next: Partial<typeof recovery>) => {
    recovery = { ...recovery, ...next };
    for (const status of ["running", "idle"])
      await React.act(async () => noteEngineChat({ ...(summary("a", "full-access") as object), status } as never));
    await wait(50);
  };
  await ends({});
  assert.equal(buttons("Resume").length, 0, "a turn that ended well has nothing to continue");

  await ends({ resumable: true, queueHeld: true });
  assert.equal(buttons("Resume").length, 0, "the queue has its own Resume");

  await ends({ queueHeld: false });
  assert.match(chat.container.textContent!, /The agent stopped before it finished/);
  await press("Resume");
  await wait(50);
  assert.deepEqual(asked.splice(0), [["resume", "a"]]);
  assert.equal(buttons("Resume").length, 0);

  await ends({ retryTurnId: "run-2" });
  await press("Try the setup again");
  await wait(50);
  assert.deepEqual(asked.splice(0), [["retrySetup", "a", "run-2"]]);
  assert.equal(buttons("Try the setup again").length, 0);

  results["/turns/resume"] = () => new Response(JSON.stringify({ code: "refused", message: "raw words" }), { status: 409 });
  await ends({ resumable: true });
  await press("Resume");
  await wait(50);
  assert.equal(chat.said.at(-1), "Could not continue. Try again.");
  assert.equal(buttons("Resume").length, 1, "a refused call leaves the button");
  assert.equal(buttons("Resume")[0]?.disabled, false);

  const env = (dom.window as unknown as { __APP_ENV__: object }).__APP_ENV__;
  Object.assign(dom.window, { __APP_ENV__: { ...env, ...READ_ONLY_ENV, apiUrl: "http://api.test" } });
  try {
    await ends({});
    assert.equal(buttons("Resume")[0]?.disabled, true, "a link that only reads continues no turn");
  } finally {
    Object.assign(dom.window, { __APP_ENV__: env });
  }
});

void test("a turn that ignores Stop offers Force stop, for that turn only", async () => {
  let state: "stopping" | "unresponsive" = "stopping";
  const forced: unknown[][] = [];
  let outcome = { outcome: "shared", sharedWith: 2 };
  results = {
    "/turns/stopState": () => ({ state, turnId: "run-1", requestedAt: at }),
    "/turns/forceStop": (args) => (forced.push(args), outcome),
  };
  const chat = await codexChat();
  const status = (value: string) =>
    React.act(async () => noteEngineChat({ ...(summary("a", "full-access") as object), status: value } as never));
  await status("idle");
  assert.equal(to("/turns/stopState", "POST").length, 0, "an idle chat asks nothing");
  await status("running");
  await wait(50);
  assert.equal(buttons("Force stop").length, 0, "the CLI still has time to stop");
  state = "unresponsive";
  await wait(2_100);
  await press("Force stop");
  assert.deepEqual(forced, [["a", "run-1"]]);
  assert.match(chat.said.at(-1)!, /2 other working chats/);
  assert.equal(buttons("Force stop").length, 0);
  await wait(2_100);
  outcome = { outcome: "killed", sharedWith: 0 };
  await press("Force stop");
  assert.equal(chat.said.length, 1, "a stop that worked says nothing more");
  await status("idle");
  assert.equal(buttons("Force stop").length, 0);
});

void test("a CLI version that is known to fail shows above the message box until it is closed or replaced", async () => {
  let version = "1.0.0";
  const row = () => ({ account: "codex", installed: true, signIn: "signed_in", version });
  const broken = { status: "broken", recommended: "1.0.2" };
  let fixed = false;
  const refreshed: unknown[][] = [];
  results = {
    "/providers/list": () => [{ ...row(), incompatible: fixed ? null : broken }],
    "/providers/refresh": (args) => (refreshed.push(args), null),
  };
  const chat = await codexChat();
  const text = () => (chat.container.textContent ?? "").replace(/[\u2068\u2069]/g, "");
  assert.match(text(), /Codex 1\.0\.0 is known to be broken\. Install version 1\.0\.2\./);
  await press("Dismiss");
  assert.doesNotMatch(text(), /known to be broken/);
  version = "1.0.1";
  await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await wait(100);
  assert.match(text(), /Codex 1\.0\.1 is known to be broken/);
  fixed = true;
  await press("Check again");
  await wait(100);
  assert.deepEqual(refreshed, [["codex"]]);
  assert.doesNotMatch(text(), /known to be broken/);
});

void test("a page that an ACP agent asks for shows in the chat while it works, and opens with a click", async () => {
  const url = "https://sign-in.test/go";
  const accepted: unknown[][] = [];
  results = {
    // The policy of an earlier test stays in the page.
    "/managedPolicy/get": () => policy({}),
    "/providers/watch": () =>
      watched([{ account: "acp-example", name: "Example", signInAddress: { id: "one", url, message: null, expiresAt: null } }]),
    "/providers/acceptSignInAddress": (args) => (accepted.push(args), true),
  };
  moreModels = [
    { value: "acp:example/m", label: "Agent M", provider: "acp:example", provider_label: "Example", supports_thinking: false, reasoning_efforts: [], capabilities: [] },
  ];
  const chat = await codexChat(undefined, undefined, undefined, undefined, "acp:example/m");
  assert.equal(to("/providers/watch", "POST").length, 0, "an idle chat watches nothing");
  await chat.send("Do it");
  await wait(100);
  assert.match(chat.container.textContent ?? "", /asks you to open a web page to continue/);
  assert.match(chat.container.textContent ?? "", /https:\/\/sign-in\.test\/go/);
  const opened = mock.method(window, "open", () => null);
  await press("Open the page");
  await wait(50);
  assert.equal(opened.mock.calls[0]?.arguments[0], url);
  assert.deepEqual(accepted, [["acp-example", "one"]]);
  assert.equal(buttons("Open the page").length, 0);
});

void test("the permission button gives the reason of a mode that a setting turned off", async () => {
  const asked: unknown[][] = [];
  results = {
    "/providers/modeLimits": (args) => (asked.push(args), [{ mode: "auto-accept-edits", reason: "managed-settings" }]),
  };
  const { container } = await codexChat();
  assert.deepEqual(asked, [["codex", "/work/app"]]);
  const button = [...container.querySelectorAll("button")].find((b) => b.getAttribute("aria-label")?.startsWith("Permissions:"))!;
  await React.act(async () => button.focus());
  assert.match(document.body.textContent ?? "", /Your organization's Claude settings turn this mode off\./);
  assert.equal(asked.length, 2, "an open list asks again");
});

void test("the modes ask for their limits again when the engine runs", async () => {
  const asked: unknown[][] = [];
  results = { "/providers/modeLimits": (args) => (asked.push(args), []) };
  engineState = "starting";
  try {
    await codexChat();
    assert.equal(asked.length, 0);
    engineState = "ready";
    // The page asks a starting engine again after two seconds.
    await wait(2_300);
    assert.equal(asked.length, 1);
  } finally {
    engineState = "ready";
  }
});

const studio = { environmentId: "studio", name: "Studio", address: "", access: "full-access", status: "online" };
const startOptions = (more: object = {}) => ({
  projects: [{ key: "app-key", name: "app", computers: ["here", "studio"], folders: ["/work/app"] }],
  models: [{ key: JSON.stringify(["codex", "gpt-test"]), name: "GPT Test", accountName: "Codex", computers: ["here", "studio"] }],
  missing: [],
  ...more,
});
const newChat = (project: object = { env_mode: "local" }, stored?: Record<string, string>) =>
  codexChat(
    ["plan_mode"],
    [],
    `new=1&project=${encodeURIComponent(JSON.stringify({ repo_provider: "local", repository: null, repo_path: "/work/app", repo_branch: null, ...project }))}`,
    stored,
  );
const menuItems = () => [...document.querySelectorAll<HTMLElement>('[role="menuitemradio"]')];
const pickStudio = async () => {
  await openMenu("Computer: This computer");
  assert.deepEqual(menuItems().map((item) => item.textContent), ["This computer", "Studio"]);
  await React.act(async () => menuItems()[1]!.click());
};
const starts = () => to("/computerLinks/start", "POST").map(({ body }) => (body.args as Array<Record<string, unknown>>)[0]!);

void test("a new chat shows no computer choice when no computer is linked, or when none has the project", async () => {
  results = { "/computerLinks/list": () => [] };
  const alone = await newChat();
  assert.doesNotMatch(alone.container.innerHTML, /Computer: /);
  assert.equal(to("/computerLinks/startOptions", "POST").length, 0);
  await mounted.pop()!();
  results = { "/computerLinks/list": () => [studio], "/computerLinks/startOptions": () => startOptions({ projects: [] }) };
  const other = await newChat();
  assert.equal(to("/computerLinks/startOptions", "POST").length, 1);
  assert.doesNotMatch(other.container.innerHTML, /Computer: /);
});

void test("a new chat starts on the linked computer that the user picked, and shows there", async () => {
  results = {
    "/computerLinks/list": () => [studio],
    "/computerLinks/startOptions": () => startOptions(),
    "/computerLinks/start": () => ({ id: "studio:x", name: "Studio" }),
  };
  const chat = await newChat({ env_mode: "worktree", worktree_base: "main" });
  await pickStudio();
  assert.equal(buttons("Computer: Studio").length, 1);
  await chat.send("fix the build");
  const [{ chatId, ...input }] = starts() as [Record<string, unknown>];
  assert.equal(typeof chatId, "string");
  assert.deepEqual(input, {
    project: "app-key",
    model: JSON.stringify(["codex", "gpt-test"]),
    text: "fix the build",
    permissionMode: input.permissionMode,
    interactionMode: "default",
    computer: "studio",
    worktree: { baseRef: "main" },
  });
  assert.deepEqual(chat.turns(), [], "the chat does not run here too");
  assert.equal(editor(chat.container).textContent, "");
  assert.match(document.querySelector('[role="dialog"]')?.textContent ?? "", /Studio/);
  // The next new chat starts from the default again.
  assert.equal(chat.container.querySelectorAll('[aria-label="Computer: This computer"]').length, 1);
});

void test("the computer keys open the choice and take the next computer", async () => {
  results = { "/computerLinks/list": () => [studio], "/computerLinks/startOptions": () => startOptions() };
  setKeyRules([
    { command: "composer.host", key: "mod+shift+h" },
    { command: "composer.cycleHost", key: "mod+shift+j" },
  ]);
  try {
    const chat = await newChat();
    const key = (init: KeyboardEventInit) =>
      React.act(async () => {
        const event = new KeyboardEvent("keydown", { ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true, ...init });
        (document.activeElement ?? editor(chat.container)).dispatchEvent(event);
      });
    await key({ key: "J", code: "KeyJ" });
    assert.equal(buttons("Computer: Studio").length, 1);
    await key({ key: "J", code: "KeyJ", repeat: true });
    assert.equal(buttons("Computer: Studio").length, 1, "a held key takes one step");
    await key({ key: "J", code: "KeyJ" });
    assert.equal(buttons("Computer: This computer").length, 1, "after the last comes the first");
    await key({ key: "H", code: "KeyH" });
    assert.deepEqual(menuItems().map((item) => item.textContent), ["This computer", "Studio"]);
  } finally {
    setKeyRules(null);
  }
});

void test("a failed start on another computer keeps the draft, and a lost answer makes no second chat", async () => {
  let answerOf: () => unknown = () => new Response(JSON.stringify({ code: "disconnected", message: "raw", reason: "offline" }), { status: 503 });
  results = {
    "/computerLinks/list": () => [studio],
    "/computerLinks/startOptions": () => startOptions(),
    "/computerLinks/start": () => answerOf(),
  };
  const chat = await newChat();
  await pickStudio();
  await chat.send("fix the build");
  assert.match(editor(chat.container).textContent!, /fix the build/);
  assert.equal(chat.said.length, 1);
  assert.doesNotMatch(chat.said[0]!, /raw/);
  assert.deepEqual(chat.turns(), []);
  answerOf = () => ({ id: "studio:x", name: "Studio" });
  await chat.send("fix the build");
  assert.equal(starts().length, 2);
  assert.equal(starts()[0]!.chatId, starts()[1]!.chatId);
  assert.equal(editor(chat.container).textContent, "");
});

void test("with the load balanced, a new chat that belongs here starts here with the same message", async () => {
  results = {
    "/computerLinks/list": () => [studio],
    "/computerLinks/startOptions": () => startOptions(),
    "/computerLinks/start": () => ({ id: null, name: "This Mac", here: { folder: "/work/app", model: { account: "codex", model: "gpt-test" } } }),
  };
  const chat = await newChat(undefined, { "skynet.load-balancing": JSON.stringify({ enabled: true, weights: { studio: 25 } }) });
  assert.equal(buttons("Computer: Automatic, the least busy computer").length, 1);
  await chat.send("fix the build");
  await wait(100);
  assert.deepEqual(starts().map(({ weights, computer }) => [weights, computer]), [[{ studio: 25 }, undefined]]);
  assert.deepEqual(chat.turns().map((turn) => turn.user_message), ["fix the build"]);
});

void test("a new chat in a WSL folder runs in that Linux system, and never on Windows when it cannot", async () => {
  const refuse = (reason: string) => new Response(JSON.stringify({ code: "refused", message: "raw", reason }), { status: 409 });
  let folder: () => unknown = () => refuse("wsl_offline");
  let start: () => unknown = () => refuse("no_computer");
  results = {
    "/sshComputers/openWslFolder": () => folder(),
    "/computerLinks/start": () => start(),
  };
  const path = "\\\\wsl.localhost\\Ubuntu\\home\\me\\app";
  const chat = await newChat({ env_mode: "local", repo_path: path });
  assert.equal(buttons("Computer: Ubuntu").length, 1);
  await chat.send("fix the build");
  assert.match(chat.said[0]!, /does not answer/);
  assert.equal(starts().length, 0);
  folder = () => ({ environmentId: "w1", name: "Ubuntu", project: "wsl-project", folder: path });
  await chat.send("fix the build");
  assert.match(chat.said[1]!, /does not have this model/);
  assert.match(editor(chat.container).textContent!, /fix the build/);
  start = () => ({ id: "w1:x", name: "Ubuntu" });
  await chat.send("fix the build");
  const { project, computer, text } = starts().at(-1)!;
  assert.deepEqual({ project, computer, text }, { project: "wsl-project", computer: "w1", text: "fix the build" });
  assert.deepEqual(chat.turns(), []);
  assert.equal(editor(chat.container).textContent, "");
});

void test("the computer choice follows the load balancing switch and a new link at once", async () => {
  const { useBalancing } = await import("@/features/computer-links/weights");
  let linked: unknown[] = [];
  results = { "/computerLinks/list": () => linked, "/computerLinks/startOptions": () => startOptions() };
  await newChat();
  assert.equal(buttons("Computer: This computer").length, 0);
  linked = [studio];
  await React.act(async () => void window.dispatchEvent(new Event("skynet:computer-links")));
  await wait(50);
  assert.equal(buttons("Computer: This computer").length, 1);
  let change: (patch: { enabled: boolean }) => void = () => {};
  function Switch() {
    change = useBalancing()[1];
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await React.act(async () => root.render(<Switch />));
  await React.act(async () => change({ enabled: true }));
  assert.equal(buttons("Computer: Automatic, the least busy computer").length, 1);
  await React.act(async () => root.unmount());
});

void test("a chat that exists does not move to a WSL folder, and a Windows folder still works", async () => {
  const desktop = window.skynetDesktop;
  let picked = "\\\\wsl.localhost\\Ubuntu\\home\\me\\app";
  results = { "/sshComputers/openWslFolder": () => ({ environmentId: "w1", name: "Ubuntu", project: "p", folder: picked }) };
  window.skynetDesktop = { ...desktop, pickFolder: async () => picked } as never;
  try {
    const chat = await codexChat();
    await React.act(async () => setDevicePrefs({ keepChatPlace: true }));
    const choose = async () => {
      await React.act(async () => chat.container.querySelector<HTMLElement>('[aria-label^="Project for this chat"]')!.click());
      await press("Open folder…");
      await wait(50);
    };
    const moves = () => calls.filter((c) => c.method === "PATCH");
    await choose();
    assert.match(chat.said.at(-1)!, /cannot move to Linux/);
    assert.deepEqual(moves(), []);
    picked = "C:\\elsewhere";
    await choose();
    assert.match(JSON.stringify(moves()), /elsewhere/);
  } finally {
    await React.act(async () => setDevicePrefs({ keepChatPlace: false }));
    window.skynetDesktop = desktop;
  }
});

void test("a folder that the agent asks for, or that holds sessions to import, is not in Linux", async () => {
  const { FolderRequestCard, FOLDER_PICKED_EVENT } = await import("./FolderRequestCard");
  const desktop = window.skynetDesktop;
  const linux = "\\\\wsl.localhost\\Ubuntu\\home\\me\\app";
  let picked = linux;
  window.skynetDesktop = { ...desktop, pickFolder: async () => picked } as never;
  const bound: string[] = [];
  const onPicked = (event: Event) => void bound.push((event as CustomEvent<{ path: string }>).detail.path);
  window.addEventListener(FOLDER_PICKED_EVENT, onPicked);
  const host = document.createElement("div");
  const root = createRoot(host);
  try {
    const chat = await newChat({ env_mode: "local", repo_path: linux });
    await React.act(async () =>
      root.render(<FolderRequestCard call={{ id: "c", tool: "request_folder", status: "done", payload: { arguments: {} } } as never} />),
    );
    await wait(50);
    const choose = async () => {
      await React.act(async () => host.querySelector("button")!.click());
      await wait(50);
    };
    await choose();
    assert.equal(chat.said.at(-1), msg("agent.workspace.linux_new_chat"));
    assert.deepEqual(bound, []);
    picked = "C:\\elsewhere";
    await choose();
    assert.deepEqual(bound, ["C:\\elsewhere"]);

    picked = linux;
    await React.act(async () => chat.container.querySelector<HTMLElement>('[aria-label^="Project for this chat"]')!.click());
    await press(msg("agent.session_import.menu"));
    await wait(50);
    assert.equal(chat.said.at(-1), msg("computer_links.wsl.windows_folder"));
    assert.equal(document.querySelector('[role="dialog"]'), null);
  } finally {
    window.removeEventListener(FOLDER_PICKED_EVENT, onPicked);
    await React.act(async () => root.unmount());
    window.skynetDesktop = desktop;
  }
});

void test("a policy without linked computers hides the computer choice", async () => {
  results = {
    "/managedPolicy/get": () => policy({ limits: { linkedEnvironments: false } }),
    "/computerLinks/list": () => [studio],
    "/computerLinks/startOptions": () => startOptions(),
  };
  // The last read policy stays for later chats, so this test comes last.
  const chat = await newChat();
  assert.doesNotMatch(chat.container.innerHTML, /Computer: /);
  await mounted.pop()!();
  // Its engine in Linux is part of this computer's setup. Windows cannot run the chat, so it must not start there.
  const linux = await newChat({ env_mode: "local", repo_path: "\\\\wsl.localhost\\Ubuntu\\home\\me\\app" });
  assert.equal(buttons("Computer: Ubuntu").length, 1);
  await linux.send("fix the build");
  assert.deepEqual(linux.turns(), []);
});
