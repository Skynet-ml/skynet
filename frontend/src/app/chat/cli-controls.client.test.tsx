/*
 * Mounts /chat in jsdom as the Mac app, with a Codex chat, and types the CLI's own commands.
 * cli-controls.render.test.ts runs this file through jiti inside `npm run test:unit`.
 * To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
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

const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { PathnameContext, SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { WizardStateProvider, GeneralistPanelProvider } = await import("@/features/agent-panel");
const { BalanceProvider, ByokKeysProvider } = await import("@/features/billing");
const { SettingsModalProvider, UserPrefsProvider, useSettingsModal } = await import(
  "@/features/settings"
);
const { PANE_TAB_OPEN_EVENT } = await import("@/features/artifacts");
const { ACCOUNTS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { markPaneTabShown } = await import("@/features/artifacts/tabs/registry");
const { writePref } = await import("@/features/settings/lib/prefs");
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

/** The settings tab that opened last. The window itself is not on this page. */
let settingsTab: string | null = null;
function SettingsProbe() {
  settingsTab = useSettingsModal().targetTab;
  return null;
}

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
                                    <SettingsProbe />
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
const shell = (id: string, more: Record<string, unknown> = {}) => ({
  id,
  tool: "shell",
  status: "done",
  startedAt: 1,
  endedAt: 2,
  payload: { arguments: { command: `run ${id}` }, background: true, ...more },
});

interface Call {
  method: string;
  path: string;
  query: URLSearchParams;
  body: Record<string, unknown>;
}
let calls: Call[] = [];
let capabilities: string[] = [];
let tools: unknown[] = [];
let plan: Record<string, unknown> = {};
/** The pane is not on this page, so the test answers for it. */
let pane = false;
const tabs: string[] = [];
window.addEventListener(PANE_TAB_OPEN_EVENT, (event) => {
  if (!pane) return event.stopImmediatePropagation();
  tabs.push((event as CustomEvent<{ kind: string }>).detail.kind);
  markPaneTabShown();
});
let hooks: () => unknown = () => ({ hooks: [], failed: false });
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

/** The local engine, for the calls that a turn makes. */
function engine(path: string): unknown {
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
  return undefined;
}

const server: typeof answer = (url, init) => {
  const { pathname: path, searchParams: query } = new URL(url, "http://api.test");
  const method = init?.method ?? "GET";
  const body = typeof init?.body === "string" ? JSON.parse(init.body) : {};
  calls.push({ method, path, query, body });
  if (path.endsWith("/subagent-stop")) return { outcome: "cancelled" };
  if (method === "DELETE") return {};
  if (method === "POST" && path.startsWith("/local/engine/")) return engine(path);
  if (method !== "GET") return undefined;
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
          reasoning_efforts: [],
          capabilities,
        },
      ],
      signed_out: [],
    };
  if (path === "/local/host-cli/commands") return { label: "Codex", commands: [] };
  if (path === "/local/host-cli/hooks") return hooks();
  const id = /\/agent\/conversations\/([ab])$/.exec(path)?.[1];
  if (id)
    return {
      ...row(id),
      messages: [
        { role: "user", content: `hello ${id}`, created_at: at },
        { role: "assistant", content: `ready ${id}`, tool_calls: tools, created_at: at, ...plan },
      ],
    };
  if (path.endsWith("/agent/conversations")) return [row("a"), row("b")];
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
  answer = () => undefined;
  plan = {};
  localStorage.clear();
  document.body.replaceChildren();
});

/** Open chat "a", which runs Codex, and get the ways to use its composer. */
async function codexChat(caps: string[] = ["plan_mode"], toolCalls: unknown[] = []) {
  localStorage.clear();
  writePref("composerModel", codex);
  calls = [];
  capabilities = caps;
  tools = toolCalls;
  hooks = () => ({ hooks: [], failed: false });
  pane = true;
  tabs.length = 0;
  answer = server;
  const said: string[] = [];
  for (const kind of ["info", "error", "success"] as const)
    mock.method(toast, kind, (text: unknown) => (said.push(String(text)), 1));
  const { container, root, show } = await renderChat("chat=a");
  mounted.push(async () => {
    await React.act(async () => root.unmount());
  });
  await wait(400);
  assert.match(container.textContent ?? "", /ready a/);
  assert.ok(to("/local/host-cli/commands").length, "the chat runs a CLI");
  /** Type a line as the user does, then press Send. */
  const send = async (text: string) => {
    await React.act(async () => {
      const view = editor(container).pmView;
      view.dispatch(view.state.tr.insertText(text, 0, view.state.doc.content.size));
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

void test("/plan turns plan mode on, the user sees it, and a click leaves it", async () => {
  const chat = await codexChat();
  assert.equal(buttons("Leave plan mode").length, 0);
  await chat.send("/plan");
  assert.equal(chat.turns().length, 0, "the name alone sends nothing");
  assert.match(buttons("Leave plan mode")[0]?.textContent ?? "", /Plan mode/);
  await press("Leave plan mode");
  assert.equal(buttons("Leave plan mode").length, 0);
  await chat.send("fix it");
  assert.equal(chat.turns().length, 1);
  assert.notEqual(chat.turns()[0]!.interaction_mode, "plan");
});

void test("/plan with a text sends the text in plan mode", async () => {
  const chat = await codexChat();
  await chat.send("/plan fix the build");
  assert.equal(chat.turns().length, 1);
  assert.equal(chat.turns()[0]!.user_message, "fix the build");
  assert.equal(chat.turns()[0]!.interaction_mode, "plan");
});

void test("a CLI with no plan mode gets no /plan as text", async () => {
  const chat = await codexChat([]);
  await chat.send("/plan fix the build");
  assert.equal(chat.turns().length, 0);
  assert.match(chat.said.join(), /\/plan/);
  assert.equal(editor(chat.container).textContent, "/plan fix the build");
});

void test("/stop stops the running terminals of this chat and nothing else", async () => {
  const chat = await codexChat(undefined, [
    shell("one"),
    shell("two"),
    shell("ended", { backgroundEnd: "completed" }),
    shell("kept", { stoppable: false }),
    { ...shell("agent"), payload: { kind: "subagent", background: true } },
  ]);
  await chat.send("/stop");
  assert.deepEqual(
    to("/subagent-stop", "POST")
      .map((c) => [c.body.call_id, c.body.conversation_id])
      .sort(),
    [
      ["one", "a"],
      ["two", "a"],
    ],
  );
  await chat.send("/stop");
  assert.equal(to("/subagent-stop", "POST").length, 2, "nothing runs now");
  assert.match(chat.said.at(-1) ?? "", /terminal/i);
  assert.equal(chat.turns().length, 0);
});

void test("/ps and /diff open their tabs, and say so when there is no pane", async () => {
  const chat = await codexChat();
  await chat.send("/ps");
  await chat.send("/diff");
  assert.deepEqual(tabs, ["subagents", "changes"]);
  assert.deepEqual(chat.said, []);
  pane = false;
  await chat.send("/diff");
  assert.match(chat.said.join(), /\/diff.* is not available/);
  assert.equal(chat.turns().length, 0);
});

void test("a CLI that cannot roll back has no edit on a message, and its replies still fork", async () => {
  await codexChat(["plan_mode"]);
  assert.equal(buttons("Edit from here").length, 0);
  assert.equal(buttons("Fork from this response").length, 1);
});

void test("a rewound message can become a command, which runs and sends nothing", async () => {
  const chat = await codexChat(["plan_mode", "rollback"]);
  const base = answer;
  answer = (url, init) =>
    /\/conversations\/a\/rewind/.test(url)
      ? init?.method === "POST"
        ? { files_restored: false }
        : { conversation: true, files: false }
      : base(url, init);
  await press("Edit from here");
  await wait(50);
  await press("Revert and keep changes");
  await wait(50);
  assert.equal(editor(chat.container).textContent, "hello a");
  await chat.send("/ps");
  assert.deepEqual(tabs, ["subagents"]);
  assert.equal(chat.turns().length, 0);
});

void test("Run plan leaves plan mode, so the CLI does the plan", async () => {
  plan = { plan: "1. fix it", proposed_plan: true };
  const chat = await codexChat();
  await chat.send("/plan");
  assert.equal(buttons("Leave plan mode").length, 1);
  await press("Run this plan");
  await wait(100);
  assert.equal(chat.turns().length, 1);
  assert.notEqual(chat.turns()[0]!.interaction_mode, "plan");
  assert.equal(buttons("Leave plan mode").length, 0);
});

void test("/delete asks first, and only the confirm deletes this chat", async () => {
  const chat = await codexChat();
  await chat.send("/delete");
  assert.match(document.body.textContent ?? "", /Delete/);
  assert.equal(calls.filter((c) => c.method === "DELETE").length, 0, "no delete before the answer");
  await press("Cancel");
  assert.equal(calls.filter((c) => c.method === "DELETE").length, 0);
  await chat.send("/delete");
  await press("Delete");
  await wait(100);
  assert.deepEqual(
    calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    ["/agent/conversations/a"],
  );
});

void test("/new with a text keeps the text as the draft of the new chat", async () => {
  const chat = await codexChat();
  await chat.send("/new look at the build");
  assert.equal(editor(chat.container).textContent, "look at the build");
  assert.doesNotMatch(chat.container.textContent ?? "", /ready a/);
  assert.equal(chat.turns().length, 0);
  await chat.send("/clear and at the tests");
  assert.equal(editor(chat.container).textContent, "and at the tests");
});

void test("/hooks lists the hooks as text and starts none", async () => {
  const chat = await codexChat();
  hooks = () => ({
    hooks: [
      {
        event: "preToolUse",
        matcher: "Bash",
        runs: "<b>lint</b>.sh",
        source: "project",
        enabled: true,
      },
      { event: "stop", matcher: "", runs: "beep", source: "user", enabled: false },
    ],
    failed: false,
  });
  await chat.send("/hooks");
  const [read] = to("/local/host-cli/hooks");
  assert.deepEqual(Object.fromEntries(read!.query), {
    provider: "codex-cli",
    folder: "/work/app",
    account: "first",
  });
  const card = document.querySelector('section[aria-label="Hooks"]')!;
  assert.match(card.textContent ?? "", /preToolUse.*Bash.*<b>lint<\/b>\.sh.*stop.*beep.*Off/);
  assert.equal(card.querySelector("b"), null, "the text of a file is not markup");
  await press("Close");
  assert.equal(document.querySelector('section[aria-label="Hooks"]'), null);
  assert.equal(chat.turns().length, 0);
});

void test("/hooks says when there is no hook, and when the CLI gave no list", async () => {
  const chat = await codexChat();
  hooks = () => ({ hooks: [], failed: true });
  await chat.send("/hooks");
  const card = () => document.querySelector('section[aria-label="Hooks"]')!;
  assert.ok(buttons("Try again").length, card().textContent ?? "");
  hooks = () => ({ hooks: [], failed: false });
  await press("Try again");
  await wait(50);
  assert.equal(buttons("Try again").length, 0);
  assert.match(card().textContent ?? "", /no hooks/i);
});

void test("/theme opens the settings, /pwd names the folder, and /archive says there is no control", async () => {
  const chat = await codexChat();
  await chat.send("/theme");
  assert.equal(settingsTab, "account");
  await chat.send("/pwd");
  assert.match(chat.said.join(), /\/work\/app/);
  await chat.send("/archive");
  assert.match(chat.said.at(-1) ?? "", /\/archive/);
  assert.doesNotMatch(chat.said.at(-1) ?? "", /only in/);
  assert.equal(chat.turns().length, 0);
});

/** Chat "a" with three Codex accounts and a turn that runs on the first one. */
async function workingChat(before?: (chat: { container: HTMLElement }) => Promise<void>) {
  const chat = await codexChat();
  answer = (url, init) => {
    const path = new URL(url, "http://api.test").pathname;
    if (path === "/local/host-cli/accounts")
      return {
        accounts: {
          "codex-cli": ["a0", "a1", "a2"].map((id) => ({
            id,
            name: `${id}@example.test`,
            default: id === "a0",
            paused: false,
          })),
        },
        chat: {},
      };
    const asked = /\/accounts\/codex-cli\/(\w+)\/status$/.exec(path)?.[1];
    if (asked)
      return { signed_in: true, name: `${asked}@example.test` };
    return server(url, init);
  };
  await React.act(async () => {
    window.dispatchEvent(new window.Event(ACCOUNTS_CHANGED_EVENT));
  });
  await wait(100);
  await before?.(chat);
  await chat.send("work");
  assert.equal(chat.turns().length, 1);
  /** The messages after the first one, each with its account. */
  const next = () =>
    chat
      .turns()
      .slice(1)
      .map((turn) => `${String(turn.user_message)} @ ${turn.account}`);
  return { ...chat, next };
}

/** The engine runs the turn on another account than a0, as its chat says, and the turn ends there. */
async function switchAccount(id: string) {
  const snapshot = engineSnapshot(`codex-${id}`);
  const frame = (sequence: number, event: string, data: unknown) => ({
    type: "frame",
    turnId: snapshot.activeTurnId,
    sequence,
    frame: { event, data },
  });
  await React.act(async () => {
    emit(
      { type: "snapshot", snapshot },
      frame(1, "message_patch", { chunk: "done" }),
      frame(2, "done", { model: "gpt-test" }),
      frame(3, "turn_end", {}),
    );
  });
  await wait(300);
}

/** Pick an account in the model menu. */
async function pickAccount(container: HTMLElement, id: string) {
  const key = (element: Element, name: string) =>
    React.act(async () => {
      element.dispatchEvent(new window.KeyboardEvent("keydown", { key: name, bubbles: true }));
    });
  const menu = [...container.querySelectorAll('button[aria-haspopup="menu"]')].find((button) =>
    button.textContent?.includes("GPT Test"),
  );
  assert.ok(menu, "the model menu shows");
  await key(menu, "Enter");
  await wait(60);
  const account = [...document.querySelectorAll<HTMLElement>('[role^="menuitem"]')].find((item) =>
    item.textContent?.includes(`${id}@example.test`),
  );
  assert.ok(account, `the menu lists ${id}`);
  await React.act(async () => account.click());
  await key(account, "Escape");
  await wait(60);
}

void test("a switch by the backend says so one time, and the chat stays on the new account", async () => {
  const chat = await workingChat();
  await switchAccount("a1");
  assert.deepEqual(
    chat.said.filter((text) => /quota/.test(text)),
    ["Codex quota reached. Switching to Account 2 (a1@example.test)."],
  );
  assert.deepEqual(chat.next(), [], "the backend continues the turn, so the chat sends nothing");
  await chat.send("go on");
  assert.deepEqual(chat.next(), ["go on @ codex-a1"]);
});

void test("a switch replaces an earlier pick of the account with no quota", async () => {
  const chat = await workingChat(({ container }) => pickAccount(container, "a0"));
  assert.equal(chat.turns()[0]!.account, "codex-a0");
  await switchAccount("a2");
  await chat.send("go on");
  assert.deepEqual(chat.next(), ["go on @ codex-a2"]);
});

void test("/secret puts a private file in the message and never the value", async () => {
  const chat = await codexChat();
  await chat.send("/secret");
  assert.equal(chat.turns().length, 0);
  const [value, name] = document.querySelectorAll<HTMLInputElement>('[role="dialog"] input');
  const type = (input: HTMLInputElement | undefined, text: string) =>
    React.act(async () => {
      assert.ok(input, "the window shows its fields");
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, text);
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  await type(value, "typed-value");
  await type(name, "MY_KEY");
  answer = (url, init) =>
    url.endsWith("/local/pasted-secrets") ? { file: "/state/secrets/files/ab" } : server(url, init);
  await press("Add to the message");
  await wait(50);
  assert.match(chat.container.textContent ?? "", /MY_KEY/, "the chip shows above the message");
  await press("Secure the key");
  await wait(50);
  assert.match(editor(chat.container).textContent ?? "", /MY_KEY \(saved in/);
  assert.equal(document.body.innerHTML.includes("typed-value"), false);
});

void test("a secret that the agent asks for in a turn goes to the engine from the chat", async () => {
  const chat = await codexChat();
  await chat.send("get the weather");
  const snapshot = engineSnapshot();
  const request = { id: "r1", chat_id: "a", kind: "secret", status: "pending", answerable: true, label: "Weather key" };
  const saved: unknown[] = [];
  answer = (url, init) => {
    if (!url.endsWith("/requests/saveSecret")) return server(url, init);
    saved.push((JSON.parse(String(init?.body)) as { args: unknown }).args);
    return { result: { ...request, status: "saved", answerable: false } };
  };
  await React.act(async () => {
    emit(
      { type: "snapshot", snapshot },
      { type: "frame", turnId: snapshot.activeTurnId, sequence: 1, frame: { event: "agent_request", data: request } },
    );
  });
  await wait(100);
  assert.match(chat.container.textContent ?? "", /The agent asks for: Weather key/);
  const field = chat.container.querySelector<HTMLInputElement>('input[type="password"]');
  await React.act(async () => {
    assert.ok(field, "the card has its field");
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field, "typed-value");
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await press("Save");
  await wait(50);
  assert.deepEqual(saved, [["a", "r1", { "": "typed-value" }]]);
  assert.equal(chat.container.querySelector('input[type="password"]'), null);
});
