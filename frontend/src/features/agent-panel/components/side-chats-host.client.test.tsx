/*
 * Mounts the Side chats tab with its host in jsdom, against a fake backend.
 * side-chats-host.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { EditorView } from "prosemirror-view";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ChatSummary } from "@/features/local-engine/types";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

// The new texts are not in the catalog before the texts of all features join it.
const texts = Object.fromEntries(
  ["title", "open_in_main", "create_refused", "create_failed", "added", "add_refused", "add_failed", "stop_failed"].map((name) => [
    `side_chats.${name}`,
    `text:${name}`,
  ]),
);

// The question picker's imports reach a stylesheet that Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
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
  HTMLButtonElement: dom.window.HTMLButtonElement,
  Element: dom.window.Element,
  SVGElement: dom.window.SVGElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  MutationObserver: dom.window.MutationObserver,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  { ...buildActiveCatalog("en"), ...texts };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };


const chat = (over: Partial<ChatSummary>): ChatSummary => ({
  id: "main",
  folder: "/code/app",
  title: "Main",
  status: "idle",
  unread: false,
  orderKey: null,
  model: { account: "claudeAgent", model: "opus", options: { effort: "high" } },
  permissionMode: "auto",
  interactionMode: "default",
  branch: null,
  worktreePath: null,
  pull: null,
  archived: false,
  pinned: false,
  done: false,
  autoDone: true,
  wakesAt: null,
  group: null,
  tags: [],
  needsAnswer: false,
  lastError: null,
  parentId: null,
  sideChat: false,
  started: true,
  createdAt: "2026-12-01T00:00:00Z",
  updatedAt: "2026-12-01T00:00:00Z",
  ...over,
});
const sideChat = (over: Partial<ChatSummary>) =>
  chat({ id: "side-1", title: "Why this way?", parentId: "main", sideChat: true, ...over });

const message = (role: "user" | "assistant", text: string) => ({
  id: role,
  turnId: "turn-1",
  role,
  createdAt: "2026-12-01T00:00:00Z",
  text,
  frames: role === "user" ? [] : [{ event: "message_patch", data: { chunk: text } }],
});
const snapshot = (id: string) => ({
  chat: id === "main" ? chat({}) : sideChat({ id }),
  nativeSessionId: null,
  messages: id === "side-1" ? [message("user", "Why this way?"), message("assistant", "Because it is short.")] : [],
  activeTurnId: null,
  queued: [],
  checkpoints: [],
  hasEarlier: false,
  steer: null,
  steerFiles: null,
  goal: null,
});

const opus = {
  value: "claude-code/opus",
  label: "Opus",
  provider: "claude-code",
  provider_label: "Claude Code",
  reasoning_efforts: ["high"],
  options: [],
};

let calls: Array<{ path: string; body: Record<string, unknown> }> = [];
/** The refusal of a path, by its end. */
let refuse: Record<string, string> = {};
let engine = "ready";
let policy: unknown = null;
/** The open stream of the side chat, so that a test can send what the engine sends. */
let stream: ReadableStreamDefaultController<Uint8Array> | null = null;
const push = (value: unknown) =>
  React.act(async () => stream!.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`)));
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "http://api.test");
  const body = typeof init?.body === "string" ? JSON.parse(init.body) : {};
  calls.push({ path: pathname, body });
  const refused = Object.entries(refuse).find(([end]) => pathname.endsWith(end));
  if (refused) return Response.json({ code: refused[1], reason: "x" }, { status: 409 });
  if (pathname.endsWith("/managedPolicy/get")) return Response.json({ result: policy });
  if (pathname.endsWith("/projectRules/get")) return Response.json({ result: null });
  if (pathname.endsWith("/engine/status")) return Response.json({ state: engine });
  if (pathname.endsWith("/engine/fork"))
    return Response.json({ result: sideChat({ id: body.newChatId, title: "Side chat", started: false }) });
  if (pathname.endsWith("/engine/turns")) return Response.json({ chatId: body.chatId });
  if (pathname.startsWith("/agent/conversations/"))
    return Response.json({ detail: "x" }, { status: refuse.history ? 500 : 404 });
  if (pathname.endsWith("/v1/threads/get")) return Response.json({ result: snapshot(body.args[0]) });
  if (pathname.endsWith("/v1/stream/open"))
    return new Response(new ReadableStream({ start: (controller) => void (stream = controller) }));
  if (pathname.endsWith("/host-cli/models")) return Response.json({ models: [opus], signed_out: [] });
  if (pathname.endsWith("/v1/models/listClis"))
    return Response.json({ result: [{ account: "claudeAgent", models: [{ id: "opus", options: [] }] }] });
  if (pathname.endsWith("/host-cli/accounts")) return Response.json({ accounts: {}, chat: {} });
  if (pathname.includes("/engine/v1/")) return Response.json({ result: [] });
  return Response.json({ code: "disconnected", reason: "x" }, { status: 503 });
}) as typeof fetch;
const sent = (end: string) => calls.filter((call) => call.path.endsWith(end)).map((call) => call.body);

const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { LocaleProvider } = await import("@/shared/providers");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { knownEngineChats, noteEngineChat } = await import("@/features/local-engine/chats");
const { sideChatsTab } = await import("@/features/artifacts/tabs/side-chats-tab");
const { SideChatsHost, askSideChat } = await import("./SideChatsHost");
const { draftSideChat, requestSideChat } = await import("@/features/side-chats");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { markPaneTabShown, PANE_TAB_OPEN_EVENT } = await import("@/features/artifacts/tabs/registry");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
// The side pane of the real app answers that it opened the tab.
window.addEventListener(PANE_TAB_OPEN_EVENT, () => markPaneTabShown());
const visited: string[] = [];
const router = { push: (href: string) => void visited.push(href), prefetch() {} } as never;
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");

const toasts: string[] = [];
for (const kind of ["error", "success"] as const)
  toast[kind] = ((content: unknown) => {
    toasts.push(String(content));
    return "";
  }) as typeof toast.error;

const roots = new Set<ReturnType<typeof createRoot>>();
beforeEach(() => {
  calls = [];
  refuse = {};
  engine = "ready";
  policy = null;
  toasts.length = 0;
  visited.length = 0;
  localStorage.clear();
  resetLayoutHintsForTests();
});
afterEach(async () => {
  for (const root of roots) await React.act(async () => root.unmount());
  roots.clear();
  document.body.replaceChildren();
});
after(() => dom.window.close());

const wait = (ms = 60) => React.act(() => new Promise<void>((r) => setTimeout(r, ms)));
const text = () => document.body.textContent ?? "";
const press = async (label: string) => {
  const button = [...document.querySelectorAll<HTMLElement>("button, [role=button]")].find(
    (each) => each.getAttribute("aria-label")?.startsWith(label) || each.textContent?.replace(/^\d/, "") === label,
  );
  assert.ok(button, `no button ${label} in ${text()}`);
  await React.act(async () => button.click());
  await wait();
};
const { Body } = sideChatsTab;

async function mount({ tab = true, props = {} as Partial<React.ComponentProps<typeof SideChatsHost>> } = {}) {
  const box = document.body.appendChild(document.createElement("div"));
  const root = createRoot(box);
  roots.add(root);
  const show = async (withTab: boolean) => {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
        <AppRouterContext.Provider value={router}>
        <TooltipProvider>
          <SideChatsHost
            chatId="main"
            folder="/code/app"
            wizardState={{}}
            trustMode="supervised"
            interactionMode="plan"
            pick={{ model: "claude-code/opus", effort: "high" }}
            cliAccounts={{}}
            fast={false}
            ultrafast={false}
            modelMenu={{ models: [], allModels: [] } as never}
            transcript={{ renderToolCall: () => null, isStepCall: () => false } as never}
            formatElapsed={String}
            onManageAccounts={() => {}}
            {...props}
          />
          {withTab && <Body ctx={{} as never} tab={{} as never} active />}
        </TooltipProvider>
        </AppRouterContext.Provider>
        </LocaleProvider>,
      ),
    );
    await wait();
  };
  await show(tab);
  return show;
}
const seed = (...chats: ChatSummary[]) => {
  for (const each of knownEngineChats()) noteEngineChat({ ...each, parentId: "gone" });
  for (const each of chats) noteEngineChat(each);
};

// The first test, because later no list of chats is missing any more.
void test("a browser that blocks its storage has no engine chats from the last time", async () => {
  const { engineHasChats } = await import("@/features/local-engine/chats");
  const before = Object.getOwnPropertyDescriptor(window, "localStorage")!;
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    get() {
      throw new DOMException("blocked", "SecurityError");
    },
  });
  try {
    assert.doesNotThrow(engineHasChats);
  } finally {
    Object.defineProperty(window, "localStorage", before);
  }
});

void test("the tab lists only the side chats of the open chat, and opens one with its messages", async () => {
  seed(chat({}), sideChat({}), sideChat({ id: "side-2", title: "Other", parentId: "else" }));
  await mount();
  assert.match(text(), /Why this way\?/);
  assert.doesNotMatch(text(), /Other/);
  await press(msg("side_chats.open"));
  assert.match(text(), /Because it is short\./);
});

void test("a chat with no side chat shows the empty state, and an engine that is off shows nothing", async () => {
  seed(chat({}));
  await mount();
  assert.match(text(), new RegExp(msg("side_chats.empty_title")));
  engine = "off";
  for (const root of roots) await React.act(async () => root.unmount());
  roots.clear();
  document.body.replaceChildren();
  await mount();
  assert.equal(text(), "");
});

void test("a new side chat is a side fork of the main chat, and an unused one goes away on Back", async () => {
  seed(chat({}));
  await mount();
  await press(msg("side_chats.new"));
  const [fork] = sent("/engine/fork");
  assert.equal(fork?.chatId, "main");
  assert.equal(fork?.sideChat, true);
  assert.match(text(), new RegExp(msg("side_chats.start_title")));
  await press(msg("side_chats.back"));
  assert.deepEqual(sent("/threads/dropUnused"), [{ args: [fork?.newChatId] }]);
});

void test("a side chat that starts after the user left its main chat goes away", async () => {
  seed(chat({}));
  await mount();
  const answer = globalThis.fetch;
  let release = () => {};
  const held = new Promise<void>((done) => (release = done));
  globalThis.fetch = async (input, init) => {
    if (String(input).endsWith("/engine/fork")) await held;
    return answer(input, init);
  };
  try {
    await press(msg("side_chats.new"));
    for (const root of roots) await React.act(async () => root.unmount());
    roots.clear();
    release();
    await wait();
    const [fork] = sent("/engine/fork");
    assert.deepEqual(sent("/threads/dropUnused"), [{ args: [fork?.newChatId] }]);
  } finally {
    globalThis.fetch = answer;
  }
});

void test("a refused start says so and opens nothing", async () => {
  seed(chat({}));
  refuse = { "/engine/fork": "refused" };
  await mount();
  await press(msg("side_chats.new"));
  assert.deepEqual(toasts, [msg("side_chats.create_refused" as never)]);
  assert.match(text(), new RegExp(msg("side_chats.empty_title")));
});

void test("a side question starts a side chat and sends the text with the main chat's modes and model", async () => {
  seed(chat({}));
  await mount({ tab: false });
  await React.act(async () => askSideChat("main", "What is a tree id?"));
  await wait(300);
  const [fork] = sent("/engine/fork");
  const turns = sent("/engine/turns");
  assert.equal(turns.length, 1, JSON.stringify(calls.map((call) => call.path)));
  assert.equal(turns[0]?.chatId, fork?.newChatId);
  assert.match(JSON.stringify(turns[0]), /What is a tree id\?/);
  assert.match(JSON.stringify(turns[0]), /"interactionMode":"plan"/);
  assert.match(JSON.stringify(turns[0]), /"account":"claudeAgent","model":"opus"/);
  assert.match(JSON.stringify(turns[0]), /"permissionMode":"approval-required"/);
});

void test("an agent's chat runs in its own mode, and a side chat in the main chat's mode", async () => {
  const say = async (words: string) => {
    const { pmView: view } = document.querySelector<HTMLElement & { pmView: EditorView }>(".ProseMirror")!;
    await React.act(async () => view.dispatch(view.state.tr.insertText(words, 0, view.state.doc.content.size)));
    await React.act(async () => document.querySelector<HTMLButtonElement>('button[type="submit"]')!.click());
    await wait(300);
  };
  const mode = () => (sent("/engine/turns").at(-1) as { permissionMode?: string } | undefined)?.permissionMode;
  const agent = { parentId: "main", title: "Reader" };
  seed(chat({}), chat({ ...agent, id: "agent-1", permissionMode: "auto-accept-edits" }), chat({ ...agent, id: "agent-2", permissionMode: undefined }));
  await mount({ props: { trustMode: "full_access" } });
  const open = async (id: string) => {
    await React.act(async () => requestSideChat({ chatId: "main", kind: "open", id }));
    await wait();
  };
  await open("agent-1");
  await say("Go on");
  assert.equal(mode(), "auto-accept-edits");
  await open("agent-2");
  await say("Go on");
  assert.equal(mode(), "approval-required", "a mode that is not known is the strictest one");
  await React.act(async () => askSideChat("main", "Why?"));
  await wait(300);
  assert.equal(sent("/engine/turns").length, 3);
  assert.equal(mode(), "full-access");
});

void test("a side chat asks with the main chat's approval card, and the answer goes to the engine", async () => {
  seed(chat({}));
  await mount();
  await React.act(async () => askSideChat("main", "List the files"));
  await wait(300);
  const [turn] = sent("/engine/turns");
  const id = String(turn?.chatId);
  const asked = { ...message("user", "List the files"), id: turn?.messageId };
  await push({ type: "snapshot", snapshot: { ...snapshot(id), activeTurnId: "turn-1", messages: [asked] } });
  const card = { id: "ask-1", tool: "Bash", arguments: { command: "ls" }, native: true, kind: "command", options: ["once"] };
  await push({ type: "frame", turnId: "turn-1", sequence: 1, frame: { event: "pending_approval", data: card } });
  await wait();
  assert.match(text(), new RegExp(msg("agent.approval.kind.command")));
  await press(msg("agent.approval.approve"));
  const answers = calls.filter((call) => JSON.stringify(call.body).includes("ask-1"));
  assert.equal(answers.length, 1);
  assert.match(JSON.stringify(answers[0]?.body), /"decision":"accept"/);
});

void test("a cited text waits in the message box of a new side chat, and the user sends it", async () => {
  seed(chat({}));
  await mount();
  await React.act(async () => draftSideChat("main", "> a tree id\n\n"));
  await wait(300);
  assert.equal(sent("/engine/fork").length, 1);
  assert.match(text() + [...document.querySelectorAll("textarea")].map((each) => each.value).join(), /a tree id/);
  assert.deepEqual(sent("/engine/turns"), []);
});

void test("a request opens an existing side chat in the panel, and its button opens it in the main view", async () => {
  seed(chat({}), sideChat({}));
  await mount();
  await React.act(async () => requestSideChat({ chatId: "main", kind: "open", id: "side-1" }));
  await wait();
  assert.match(text(), /Because it is short\./);
  assert.deepEqual(sent("/engine/fork"), []);
  await press(msg("side_chats.open_in_main" as never));
  assert.equal(visited.length, 1);
  assert.match(visited[0]!, /side-1/);
});

void test("the setting opens a side chat in the main view, and a modified click takes the panel", async () => {
  seed(chat({}), sideChat({}));
  await React.act(async () => setDevicePrefs({ sideChatTarget: "main" }));
  await mount();
  await press(msg("side_chats.open"));
  assert.match(visited.join(), /side-1/);
  assert.doesNotMatch(text(), /Because it is short\./);
  const row = [...document.querySelectorAll<HTMLElement>("button")].find((each) =>
    each.getAttribute("aria-label")?.startsWith(msg("side_chats.open")),
  )!;
  await React.act(async () => row.dispatchEvent(new MouseEvent("click", { bubbles: true, metaKey: true })));
  await wait();
  assert.match(text(), /Because it is short\./);
  assert.equal(visited.length, 1);
  await React.act(async () => setDevicePrefs({ sideChatTarget: "panel" }));
});

void test("a side question for another chat waits for that chat", async () => {
  seed(chat({}));
  await mount({ tab: false });
  await React.act(async () => askSideChat("another", "Hello"));
  await wait();
  assert.deepEqual(sent("/engine/fork"), []);
});

void test("merge back adds the side chat to the main chat, and a refusal says when it can", async () => {
  seed(chat({}), sideChat({}));
  await mount();
  await press(msg("side_chats.open"));
  await press(msg("side_chats.add_to_chat"));
  assert.deepEqual(sent("/threads/mergeBack"), [{ args: ["side-1"] }]);
  refuse = { "/threads/mergeBack": "refused" };
  await press(msg("side_chats.add_to_chat"));
  assert.deepEqual(toasts, [msg("side_chats.added" as never), msg("side_chats.add_refused" as never)]);
});

void test("a side chat that cannot load shows the failure and loads again", async () => {
  seed(chat({}), sideChat({}));
  refuse = { history: "x" };
  await mount();
  await press(msg("side_chats.open"));
  assert.match(text(), new RegExp(msg("side_chats.load_failed")));
  refuse = {};
  await press(msg("notifications.retry"));
  assert.match(text(), /Because it is short\./);
});

void test("the open side chat stays open while another tab shows", async () => {
  seed(chat({}), sideChat({}));
  const show = await mount();
  await press(msg("side_chats.open"));
  await show(false);
  assert.doesNotMatch(text(), /Because it is short\./);
  await show(true);
  assert.match(text(), /Because it is short\./);
});

const WITHOUT_CLAUDE = { organization: "Acme", lockedSettings: [], values: {}, limits: { allowedDrivers: ["codex"] } };

void test("a policy that does not allow the CLI stops a side question, and its text waits in the message box", async () => {
  seed(chat({}));
  policy = WITHOUT_CLAUDE;
  await mount();
  await React.act(async () => askSideChat("main", "What is a tree id?"));
  await wait(300);
  assert.deepEqual(sent("/engine/turns"), []);
  assert.deepEqual(toasts, ["Acme does not allow Claude Code."]);
  const box = () => document.querySelector(".ProseMirror")?.textContent ?? "";
  assert.match(box(), /What is a tree id\?/);
  await React.act(async () => document.querySelector<HTMLButtonElement>('button[type="submit"]')!.click());
  await wait(300);
  assert.deepEqual(sent("/engine/turns"), []);
  assert.equal(toasts.length, 2);
  assert.match(box(), /What is a tree id\?/, "the text that did not go out stays");
});

for (const allowed of [false, true])
  void test(`a late answer ${allowed ? "goes out" : "stays when the policy does not allow the CLI"}`, async () => {
    seed(chat({}));
    await mount();
    await React.act(async () => askSideChat("main", "Pick one"));
    await wait(300);
    const [turn] = sent("/engine/turns");
    const asked = { ...message("user", "Pick one"), id: turn?.messageId };
    await push({ type: "snapshot", snapshot: { ...snapshot(String(turn?.chatId)), activeTurnId: "turn-1", messages: [asked] } });
    const frame = (sequence: number, event: string, data: object) =>
      push({ type: "frame", turnId: "turn-1", sequence, frame: { event, data } });
    const question = { id: "q", header: "Color", question: "Which color?", options: [{ label: "Blue" }, { label: "Red" }] };
    await frame(1, "user_input_request", { request_id: "ask-1", questions: [question] });
    await frame(2, "user_input_resolved", { request_id: "ask-1", expired: true });
    await wait();
    policy = allowed ? { ...WITHOUT_CLAUDE, limits: {} } : WITHOUT_CLAUDE;
    await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
    await wait();
    refuse = { "/approvals/answerQuestion": "not_found" };
    const blue = [...document.querySelectorAll<HTMLElement>("button, [role=radio]")].find((each) => each.textContent?.includes("Blue"));
    await React.act(async () => blue!.click());
    await wait(500);
    assert.equal(/Which color\?/.test(text()), !allowed, "a refused answer keeps its card");
    assert.deepEqual(toasts, allowed ? [] : ["Acme does not allow Claude Code."]);
    assert.equal(calls.filter((call) => JSON.stringify(call.body).includes("Blue")).length > 0, allowed);
  });

void test("a link that only reads shows a side chat, and cannot start, answer or change one", async () => {
  const page = dom.window as unknown as { __APP_ENV__: object };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = { ...before, ...READ_ONLY_ENV, apiUrl: "http://api.test" };
  try {
    seed(chat({}), sideChat({ title: "Why Postgres" }));
    await mount();
    const has = (key: Parameters<typeof msg>[0]) => document.body.innerHTML.includes(msg(key));
    assert.match(text(), /Why Postgres/);
    assert.equal(has("side_chats.new"), false);
    await React.act(async () => askSideChat("main", "List the files"));
    await wait(300);
    await press(msg("side_chats.open"));
    assert.equal(has("phone_access.read_only.chat"), true);
    assert.equal(has("side_chats.add_to_chat"), false);
    assert.equal(calls.some((call) => /threads\/(fork|create|mergeBack)|engine\/turns$/.test(call.path)), false);
  } finally {
    page.__APP_ENV__ = before;
  }
});
