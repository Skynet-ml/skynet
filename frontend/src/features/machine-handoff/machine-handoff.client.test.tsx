/*
 * Mounts the move of a chat in jsdom: menu item, dialog and status, with a fake backend.
 * machine-handoff.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { ChatStreamEvents } from "@/features/local-engine/chat-stream";
import type { HandoffOptions } from "@/features/local-engine/types";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type * as Radix from "radix-ui";
import type * as TooltipModule from "@/shared/ui/primitives/tooltip";
import type * as Chats from "@/features/local-engine/chats";
import type * as Handoff from "./index";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  DocumentFragment: dom.window.DocumentFragment,
  File: dom.window.File,
  FileReader: dom.window.FileReader,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  customElements: dom.window.customElements,
  HTMLButtonElement: dom.window.HTMLButtonElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  SVGElement: dom.window.SVGElement,
  KeyboardEvent: dom.window.KeyboardEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
// jsdom does not lay out or scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.HTMLElement.prototype.scrollTo = () => {};
dom.window.matchMedia = globalThis.matchMedia;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://127.0.0.1", appVersion: "", localMode: true };

const root = `${process.cwd()}/src/`;
const jiti = createJiti(import.meta.url, {
  jsx: { runtime: "classic" },
  alias: { "@/": root },
  moduleCache: true,
});
function stub(id: string, exports: Record<string, unknown>, resolved = jiti.resolve(id)) {
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module as (typeof jiti.cache)[string];
}

const opened: string[] = [];
const toasts: string[] = [];
stub("react", React as unknown as Record<string, unknown>);
// The package has another file for `import` than for `require`.
stub(
  "react-toastify",
  { cssTransition: () => () => null, toast: { error: (message: string) => toasts.push(message), success: () => {} } },
  fileURLToPath(import.meta.resolve("react-toastify")),
);
// The message list has its own tests, and it needs the whole chat panel.
stub("@/features/agent-panel/engine-thread", {
  __esModule: true,
  default: ({ messages, header }: { messages: Array<{ id: string; text: string }>; header?: React.ReactNode }) => (
    <div data-thread>
      {header}
      {messages.map(({ id, text: said }) => (
        <p key={id}>{said.startsWith("http") ? <a href={said}>{said}</a> : said}</p>
      ))}
    </div>
  ),
});
// Its icon package has another file for `import` than for `require`.
stub("@/shared/ui/provider-logo", { __esModule: true, ProviderLogo: () => null });
// It has its own test beside it.
stub("@/features/agent-panel/engine-requests", {
  __esModule: true,
  default: ({ chatId }: { chatId: string }) => <div data-requests={chatId} />,
});
stub("@/features/settings", { useSettingsActions: () => ({ openTo: (tab: string) => opened.push(tab) }) });

/** Skynet's backend: `answers` has the reply of each engine method, and `lines` feeds the open watches. */
const calls: Array<{ method: string; args: unknown }> = [];
let answers: Record<string, () => unknown> = {};
let engineState = "ready";
const lines = new Map<string, ReadableStreamDefaultController<Uint8Array>>();
const json = (body: unknown, status = 200) => Response.json(body, { status });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.split("/local/engine/")[1] ?? "";
  if (path === "status") return json({ state: engineState, message: null });
  const method = path.replace("v1/", "");
  const body = init?.body ? JSON.parse(String(init.body)) : null;
  if (method.endsWith("/watch")) {
    if (answers[method]) return answers[method]() as Response;
    return new Response(new ReadableStream<Uint8Array>({ start: (controller) => void lines.set(method, controller) }));
  }
  calls.push({ method, args: body?.args ?? body });
  const answer = answers[method]?.() ?? null;
  return answer instanceof Response ? answer : json({ result: answer, chatId: body?.chatId });
}) as typeof fetch;

const { act } = React;
const { createRoot } = await import("react-dom/client");
const host = document.body.appendChild(document.createElement("div"));
let view: ReturnType<typeof createRoot>;
const settle = () => act(async () => void (await new Promise((done) => setTimeout(done, 30))));
const send = async (method: string, value: unknown) => {
  await act(async () => lines.get(method)!.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`)));
  await settle();
};
const text = () => document.body.textContent ?? "";
const button = (name: string) =>
  [...document.querySelectorAll("button")].find((each) => (each.getAttribute("aria-label") ?? each.textContent?.trim()) === name);
const press = async (name: string) => {
  const found = button(name);
  assert.ok(found, `no button "${name}" in: ${text()}`);
  await act(async () => found.click());
  await settle();
};
const type = async (name: string, value: string) => {
  const found = document.querySelector<HTMLInputElement | HTMLTextAreaElement>(`[aria-label="${name}"]`);
  assert.ok(found, `no field "${name}" in: ${text()}`);
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(found), "value")!.set!.call(found, value);
    found.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle();
};
const called = (method: string) => calls.filter((call) => call.method === method).map((call) => call.args);

const { Popover } = await jiti.import<typeof Radix>("radix-ui");
const { noteEngineChat } = await jiti.import<typeof Chats>("@/features/local-engine/chats");
const { TooltipProvider } = await jiti.import<typeof TooltipModule>("@/shared/ui/primitives/tooltip");
const { ChatHandoff, ChatHandoffItem, HandoffRequestCard, MoveChatHost } = await jiti.import<typeof Handoff>("./index.ts");

const CHAT = "chat-1";
const options: HandoffOptions = {
  computers: [
    { environmentId: "env-a", projectId: "p-1", name: "Studio", block: null },
    { environmentId: "env-b", projectId: null, name: "Laptop", block: "no_repository" },
  ],
  messages: 3,
  code: { branch: "fix/login", commitsNotPushed: 2, filesNotCommitted: 1 },
  waits: false,
};
const app = (chat = CHAT) => (
  <TooltipProvider>
    <Popover.Root defaultOpen>
      <Popover.Content>
        <ChatHandoffItem chat={chat} />
      </Popover.Content>
    </Popover.Root>
    <MoveChatHost />
    <ChatHandoff chatId={chat}>
      <textarea aria-label="message box" />
    </ChatHandoff>
  </TooltipProvider>
);
const show = async (chat?: string) => {
  await act(async () => view.render(app(chat)));
  await settle();
};
const box = () => document.querySelector('[aria-label="message box"]');

beforeEach(() => {
  calls.length = 0;
  toasts.length = 0;
  answers = { "handoff/linked": () => true, "movedChat/choices": () => CHOICES };
  engineState = "ready";
  lines.clear();
  opened.length = 0;
  localStorage.clear();
  noteEngineChat({ id: CHAT } as Parameters<typeof noteEngineChat>[0]);
  view = createRoot(host);
});
afterEach(() => act(async () => view.unmount()));
after(() => dom.window.close());

// jsdom's files are not Node's, and only Node has object URLs here.
URL.createObjectURL = () => "blob:picture";
URL.revokeObjectURL = () => {};

void test("the menu item opens the dialog, and Move starts the move to the picked computer", async () => {
  answers["handoff/options"] = () => options;
  await show();
  await press("Move to another computer");
  assert.deepEqual(called("handoff/options"), [[CHAT]]);
  for (const part of ["Studio", "Laptop", "The repository is not on that computer.", "fix/login", "2 commits not pushed", "1 file not committed", "3 messages"]) {
    assert.ok(text().includes(part), `"${part}" is not in: ${text()}`);
  }
  await press("Move to Studio");
  assert.deepEqual(called("handoff/start"), [[CHAT, "env-a", "p-1"]]);
});

void test("a chat that is not in the engine has no menu item and no watch", async () => {
  await show("hosted-chat");
  assert.equal(button("Move to another computer"), undefined);
  assert.equal(lines.size, 0);
  assert.deepEqual(calls, []);
  assert.ok(box());
});

void test("the menu item is hidden without a linked computer, and when the engine does not say", async () => {
  answers["handoff/linked"] = () => false;
  await show();
  assert.deepEqual(called("handoff/linked"), [[]]);
  assert.equal(button("Move to another computer"), undefined);
  await act(async () => view.unmount());
  view = createRoot(host);
  answers["handoff/linked"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await show();
  assert.equal(button("Move to another computer"), undefined);
  assert.ok(!text().includes("raw engine text"));
  assert.deepEqual(toasts, []);
});

void test("a chat that moves or moved shows its status although no computer is linked now", async () => {
  answers["handoff/linked"] = () => false;
  await show();
  assert.equal(button("Move to another computer"), undefined);
  await send("handoff/watch", { phase: "moving", computer: "Studio", startedAt: Date.now() });
  assert.ok(text().includes("Moving to Studio"));
  assert.equal(box(), null);
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  assert.ok(text().includes("This chat continues on Studio"));
  assert.equal(box(), null);
});

void test("the last computer went away after the menu opened: the dialog leads to the settings of linked computers", async () => {
  answers["handoff/options"] = () => ({ ...options, computers: [] });
  await show();
  await press("Move to another computer");
  assert.ok(text().includes("Link another computer first"));
  await press("Open Settings");
  assert.deepEqual(opened, ["code"]);
  assert.deepEqual(called("handoff/start"), []);
});

void test("options that do not load can be read again", async () => {
  answers["handoff/options"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await show();
  await press("Move to another computer");
  assert.ok(text().includes("Could not load your computers"));
  assert.ok(!text().includes("raw engine text"));
  answers["handoff/options"] = () => options;
  await press("Try again");
  assert.ok(text().includes("Studio"));
});

void test("unknown Git facts are not shown as pushed", async () => {
  answers["handoff/options"] = () => ({ ...options, code: { branch: null, commitsNotPushed: null, filesNotCommitted: 0 } });
  await show();
  await press("Move to another computer");
  assert.ok(text().includes("3 messages"));
  assert.ok(!text().includes("All committed and pushed"));
});

void test("the message box hides only while the chat moves and after it moved", async () => {
  await show();
  assert.ok(box());
  await send("handoff/watch", { phase: "waiting", computer: "Studio" });
  assert.ok(text().includes("Moves to Studio after this answer"));
  assert.ok(box());
  await press("Keep it here");
  assert.deepEqual(called("handoff/cancel"), [[CHAT]]);
  await send("handoff/watch", { phase: "moving", computer: "Studio", startedAt: new Date().toISOString() });
  assert.ok(text().includes("Moving to Studio"));
  assert.equal(box(), null);
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  assert.ok(text().includes("This chat continues on Studio"));
  assert.equal(box(), null);
});

void test("a failed move gives the message box back, says why, and can run again", async () => {
  await show();
  await send("handoff/watch", { phase: "failed", computer: "Studio", reason: "conflicts" });
  assert.ok(text().includes("The code has merge conflicts. Resolve them first. The chat and its files are still here."));
  assert.ok(box());
  await press("Try again");
  assert.deepEqual(called("handoff/retry"), [[CHAT]]);
  answers["handoff/cancel"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await press("Continue here");
  assert.deepEqual(toasts, ["That did not work. The chat did not change. Try again."]);
});

const NO_LINKS = {
  organization: "Acme",
  supportUrl: null,
  values: {},
  limits: { linkedEnvironments: false },
  lockedSettings: [],
};

void test("a policy without linked computers takes away the menu item and the repeat of a failed move", async () => {
  answers["managedPolicy/get"] = () => NO_LINKS;
  await show();
  assert.equal(Boolean(button("Move to another computer")), false);
  await send("handoff/watch", { phase: "failed", computer: "Studio", reason: "conflicts" });
  assert.equal(Boolean(button("Try again")), false);
  assert.ok(button("Continue here"));
});

const there = (over = {}) => ({
  title: "Fix the login",
  computer: "Studio",
  messages: [{ id: "m1", text: "Hello from there" }],
  hasEarlier: true,
  working: true,
  model: { account: "codex", model: "m" },
  permissionMode: "auto",
  interactionMode: "default",
  ...over,
});

void test("a move that ends while the user looks opens the chat there, to read only", async () => {
  await show();
  await send("handoff/watch", { phase: "moving", computer: "Studio", startedAt: Date.now() });
  assert.equal(lines.has("movedChat/watch"), false);
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  assert.ok(document.querySelector('[aria-label="Loading the chat"]'));
  await send("movedChat/watch", there());
  for (const part of ["Fix the login", "The agent works now on Studio", "Hello from there", "To answer, open the chat on Studio."])
    assert.ok(text().includes(part), `"${part}" is not in: ${text()}`);
  await press("Earlier messages");
  assert.deepEqual(called("movedChat/loadEarlier"), [[CHAT]]);
  await send("movedChat/watch", there({ hasEarlier: false, working: false }));
  assert.equal(button("Earlier messages"), undefined);
  assert.ok(text().includes("Continues on Studio"));
});

void test("a chat there takes an answer only over a full link, and a lost answer goes again with the same id", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: false }));
  const message = "Write a message to the chat on Studio";
  assert.equal(document.querySelector(`[aria-label="${message}"]`), null);
  await send("movedChat/watch", there({ canAnswer: true }));
  assert.ok(!text().includes("To answer, open the chat on Studio."));
  assert.equal(button("Send")!.disabled, true);
  await type(message, "Go on");
  answers["movedChat/send"] = () => json({ code: "refused", message: "raw engine text", reason: "offline" }, 409);
  await press("Send");
  assert.ok(text().includes("The other computer is not connected."));
  assert.ok(!text().includes("raw engine text"));
  answers["movedChat/send"] = () => json({ code: "refused", message: "raw engine text", reason: "import_unfinished" }, 409);
  await press("Send");
  assert.ok(text().includes("import of this chat is not finished"), text());
  delete answers["movedChat/send"];
  await press("Send");
  const sent = called("movedChat/send") as Array<[string, { messageId: string; text: string }]>;
  assert.deepEqual(sent.map(([chat, { text: words }]) => [chat, words]), [[CHAT, "Go on"], [CHAT, "Go on"], [CHAT, "Go on"]]);
  assert.equal(new Set(sent.map(([, { messageId }]) => messageId)).size, 1);
  assert.equal(document.querySelector<HTMLTextAreaElement>(`[aria-label="${message}"]`)!.value, "");
  await type(message, "Go on");
  await press("Send");
  assert.notEqual((called("movedChat/send") as typeof sent)[3]![1].messageId, sent[0]![1].messageId);
});

const MODES = ["approval-required", "auto-accept-edits", "auto", "full-access"];
const cli = (account: string, planMode: boolean, models: string[]) => ({
  account,
  driver: account,
  name: account,
  enabled: true,
  installed: true,
  steer: true,
  images: true,
  planMode,
  replySuggestions: null,
  continuation: null,
  models: models.map((id) => ({ id, name: `Model ${id}`, options: [] })),
});
const signIn = (account: string, permissionModes: string[], email: string | null = null) => ({
  account,
  installed: true,
  signIn: "signed_in",
  email,
  permissionModes,
});
const CHOICES = {
  clis: [cli("codex", true, ["m", "n"]), cli("codex-2", false, ["m"])],
  accounts: [signIn("codex", MODES, "one@there.test"), signIn("codex-2", ["approval-required", "full-access"], "two@there.test")],
};
const changes = () =>
  calls
    .filter(({ method }) => /^movedChat\/(set|send)/.test(method))
    .map(({ method, args }) => [method.split("/")[1], (args as unknown[])[1]]);

void test("the message there uses the model and the modes that the user picks, and a refused pick stops it", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true, working: false }));
  assert.deepEqual(called("movedChat/choices"), [[CHAT]]);
  const message = "Write a message to the chat on Studio";
  const plan = () => button("Plan mode")!;
  assert.equal(plan().getAttribute("aria-pressed"), "false");
  assert.ok(text().includes("one@there.test"), text());
  await press("Plan mode");
  await press("Permissions: Auto");
  assert.deepEqual(changes(), [], "a pick waits for the message");
  await type(message, "Go on");
  answers["movedChat/setInteractionMode"] = () => json({ code: "unsupported", message: "raw engine text" }, 409);
  await press("Send");
  assert.deepEqual(changes(), [["setPermissionMode", "full-access"], ["setInteractionMode", "plan"]]);
  assert.ok(!text().includes("raw engine text"));
  assert.equal(document.querySelector<HTMLTextAreaElement>(`[aria-label="${message}"]`)!.value, "Go on");
  delete answers["movedChat/setInteractionMode"];
  // The other computer tells of the first change, so the repeat sends only the second one.
  await send("movedChat/watch", there({ canAnswer: true, working: false, permissionMode: "full-access" }));
  await press("Send");
  assert.deepEqual(changes().slice(2).map(([name]) => name), ["setInteractionMode", "send"]);
  // The pick is there now, so a later change from there counts.
  await send("movedChat/watch", there({ canAnswer: true, working: false, permissionMode: "full-access", interactionMode: "plan" }));
  await send("movedChat/watch", there({ canAnswer: true, working: false, permissionMode: "auto" }));
  assert.equal(plan().getAttribute("aria-pressed"), "false");
  await type(message, "More");
  await press("Send");
  assert.deepEqual(changes().slice(4).map(([name]) => name), ["send"]);
});

void test("a server of the chat there opens on this computer, and it can close again", async () => {
  const pages: unknown[] = [];
  dom.window.open = ((url: unknown) => void pages.push(url)) as unknown as typeof dom.window.open;
  let localPort: number | null = null;
  answers["movedChat/servers"] = () => [{ port: 5173, name: "node", localPort }];
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true, working: false }));
  assert.ok(text().includes("localhost:5173"), text());
  const opens = "Open localhost:5173 on this computer";
  answers["movedChat/openPort"] = () => json({ code: "refused", message: "raw engine text", reason: "tunnel_off" }, 409);
  await press(opens);
  assert.deepEqual([toasts.length, pages.length], [1, 0]);
  assert.match(toasts[0]!, /^Studio does not let other computers open its servers/);
  answers["movedChat/openPort"] = () => ({ localPort: (localPort = 49152) });
  await press(opens);
  assert.deepEqual(called("movedChat/openPort"), [[CHAT, 5173], [CHAT, 5173]]);
  assert.deepEqual(pages, ["http://localhost:49152"]);
  assert.ok(text().includes("Open here on port 49152"));
  answers["movedChat/closePort"] = () => (localPort = null);
  await press("Stop opening localhost:5173 here");
  assert.deepEqual(called("movedChat/closePort"), [[CHAT, 5173]]);
  assert.equal(button("Stop opening localhost:5173 here"), undefined);
});

void test("a paired browser that may open ports but not write still opens a server of the chat there", async () => {
  const env = (dom.window as unknown as { __APP_ENV__: Record<string, unknown> }).__APP_ENV__;
  Object.assign(env, { paired: true, pairedScopes: "orchestration:read access:read access:write" });
  try {
    answers["movedChat/servers"] = () => [{ port: 5173, name: "node", localPort: null }];
    await show();
    await send("handoff/watch", { phase: "moved", computer: "Studio" });
    await press("Open there");
    await send("movedChat/watch", there({ canAnswer: true, working: false }));
    assert.ok(button("Open localhost:5173 on this computer"), text());
    assert.ok(text().includes("To answer, open the chat on Studio."));
  } finally {
    delete env.paired;
    delete env.pairedScopes;
  }
});

void test("a localhost link in the chat there opens the page of that computer, and another link stays as it is", async () => {
  const pages: unknown[] = [];
  dom.window.open = ((url: unknown) => void pages.push(url)) as unknown as typeof dom.window.open;
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  const [first] = there().messages;
  const links = ["http://localhost:5173/a?b=1#c", "http://127.0.0.1/", "https://example.com/"];
  await send("movedChat/watch", there({ messages: links.map((link) => ({ ...first!, id: link, text: link })) }));
  const click = async (href: string) => {
    const event = new dom.window.MouseEvent("click", { bubbles: true, cancelable: true });
    // jsdom cannot open a page.
    dom.window.addEventListener("click", (last) => (stopped.push(last.defaultPrevented), last.preventDefault()), { once: true });
    await act(async () => void document.querySelector(`a[href="${href}"]`)!.dispatchEvent(event));
    await settle();
  };
  const stopped: boolean[] = [];
  answers["movedChat/openPort"] = () => ({ localPort: 49152 });
  await click(links[0]!);
  assert.deepEqual(pages, ["http://localhost:49152/a?b=1#c"]);
  answers["movedChat/openPort"] = () => json({ code: "refused", message: "raw engine text", reason: "needs_full_access" }, 409);
  await click(links[1]!);
  assert.deepEqual(called("movedChat/openPort"), [[CHAT, 5173], [CHAT, 80]]);
  assert.match(toasts[0]!, /needs full access/);
  await click(links[2]!);
  assert.equal(called("movedChat/openPort").length, 2);
  assert.equal(pages.length, 1);
  assert.equal(stopped[0], false);

  const other = async (button: number) => {
    const event = new dom.window.MouseEvent("auxclick", { bubbles: true, cancelable: true, button });
    await act(async () => void document.querySelector(`a[href="${links[0]}"]`)!.dispatchEvent(event));
    await settle();
    return event.defaultPrevented;
  };
  answers["movedChat/openPort"] = () => ({ localPort: 49152 });
  assert.equal(await other(2), false, "the right button keeps its menu");
  assert.equal(pages.length, 1);
  assert.equal(await other(1), true);
  assert.deepEqual(pages.slice(1), ["http://localhost:49152/a?b=1#c"]);
});

void test("a CLI there without the mode of the chat gets its strictest one, and no plan mode", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  const account = { model: { account: "codex-2", model: "m" } };
  await send("movedChat/watch", there({ canAnswer: true, working: false, ...account, interactionMode: "plan" }));
  assert.equal(button("Plan mode"), undefined);
  await type("Write a message to the chat on Studio", "Go on");
  await press("Send");
  assert.deepEqual(changes().slice(0, 2), [["setPermissionMode", "approval-required"], ["setInteractionMode", "default"]]);
  assert.equal(changes()[2]![0], "send");
});

void test("another account there goes first, then the mode that this account needs", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true, working: false }));
  const key = async (target: Element | null | undefined, name: string) => {
    assert.ok(target, text());
    await act(async () => target.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: name, bubbles: true })));
    await settle();
  };
  await key([...document.querySelectorAll('[role="combobox"]')].find((each) => each.textContent === "one@there.test"), "Enter");
  await key([...document.querySelectorAll('[role="option"]')].find((each) => each.textContent === "two@there.test"), "Enter");
  await type("Write a message to the chat on Studio", "Go on");
  await press("Send");
  assert.deepEqual(changes().slice(0, 2), [
    ["setModel", { account: "codex-2", model: "m" }],
    ["setPermissionMode", "approval-required"],
  ]);
  assert.equal(changes()[2]![0], "send");
});

const pickFiles = async (...files: File[]) => {
  const picker = document.querySelector<HTMLInputElement>('input[type="file"]')!;
  Object.defineProperty(picker, "files", { configurable: true, value: files });
  await act(async () => void picker.dispatchEvent(new dom.window.Event("change", { bubbles: true })));
  await settle();
};

void test("a message there waits for a picture that the app still reads from the clipboard of Windows", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true }));
  await type("Write a message to the chat on Studio", "Go on");
  let finish = (_png: null) => {};
  const desktop = dom.window as unknown as { skynetDesktop?: unknown };
  const before = desktop.skynetDesktop;
  desktop.skynetDesktop = { takeWslImagePaste: () => new Promise((resolve) => (finish = resolve)) };
  const paste = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.assign(paste, { clipboardData: { files: [], types: [], getData: () => "" } });
  await act(async () => void document.querySelector('[aria-label="Write a message to the chat on Studio"]')!.dispatchEvent(paste));
  desktop.skynetDesktop = before;
  assert.equal(button("Send")!.disabled, true);
  await act(async () => finish(null));
  assert.equal(button("Send")!.disabled, false);
});

void test("a message there can have files only, and a repeat sends the same files with the same id", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true }));
  assert.ok(document.querySelector(`[data-requests="${CHAT}"]`));
  answers["movedChat/addFile"] = () => ({ type: "file", id: "stored", name: "notes.zip", mimeType: "application/zip", sizeBytes: 5 });
  await pickFiles(new File(["hello"], "notes.zip", { type: "application/zip" }), new File(["dot"], "dot.png", { type: "image/png" }));
  assert.ok(text().includes("notes.zip"), text());
  answers["movedChat/send"] = () => json({ code: "disconnected", message: "raw engine text" }, 503);
  await press("Send");
  assert.ok(text().includes("notes.zip"));
  delete answers["movedChat/send"];
  await press("Send");
  const sent = called("movedChat/send") as Array<[string, Record<string, unknown>]>;
  assert.deepEqual(sent[0], sent[1]);
  assert.deepEqual(sent[1]![1], {
    messageId: sent[1]![1].messageId,
    text: "",
    attachments: [{ name: "dot.png", mimeType: "image/png", data: btoa("dot") }],
    uploads: [{ type: "file", id: "stored", name: "notes.zip", mimeType: "application/zip", sizeBytes: 5 }],
  });
  const pieces = called("movedChat/addFile") as Array<[string, Record<string, unknown>]>;
  assert.equal(pieces.length, 1, "the repeat does not store the file again");
  assert.deepEqual(pieces[0], [CHAT, { uploadId: pieces[0]![1].uploadId, name: "notes.zip", mimeType: "application/zip", sizeBytes: 5, offset: 0, data: btoa("hello") }]);
  assert.ok(!text().includes("notes.zip"));
  assert.equal(button("Send")!.disabled, true);
});

void test("a large file goes in pieces, starts again after a failed piece, and a refused message stores it again", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true }));
  const MB = 1024 * 1024;
  const size = 20 * MB + 1;
  type Piece = { uploadId: string; offset: number; data: string };
  const pieces = () => called("movedChat/addFile").map((args) => (args as [string, Piece])[1]);
  const until = async (done: () => boolean) => {
    for (let time = 0; time < 200 && !done(); time++)
      await act(async () => {
        await new Promise((next) => setTimeout(next, 10));
      });
    assert.ok(done(), text());
  };
  answers["movedChat/addFile"] = () => (pieces().length === 2 ? json({ code: "disconnected", message: "raw engine text" }, 503) : null);
  await pickFiles(new File([new Uint8Array(size)], "big.bin"));
  assert.deepEqual(toasts, []);
  await press("Send");
  await until(() => text().includes("The message was not sent"));
  assert.equal(called("movedChat/send").length, 0);
  answers["movedChat/addFile"] = () => (pieces().at(-1)!.offset === 16 * MB ? { type: "file", id: "stored", name: "big.bin", mimeType: "application/octet-stream", sizeBytes: size } : null);
  answers["movedChat/send"] = () => json({ code: "refused", message: "raw engine text" }, 409);
  await press("Send");
  await until(() => called("movedChat/send").length === 1 && !button("Send")!.disabled);
  const second = pieces().slice(2);
  assert.deepEqual(second.map(({ offset }) => offset), [0, 8 * MB, 16 * MB]);
  assert.equal(second.reduce((sum, { data }) => sum + atob(data).length, 0), size);
  assert.equal(new Set(second.map(({ uploadId }) => uploadId)).size, 1);
  assert.notEqual(second[0]!.uploadId, pieces()[0]!.uploadId);
  delete answers["movedChat/send"];
  await press("Send");
  await until(() => called("movedChat/send").length === 2);
  assert.equal(pieces().length, 8);
  assert.ok(!text().includes("raw engine text"));
});

const sized = (name: string, type: string, size: number) => Object.defineProperty(new File(["x"], name, { type }), "size", { value: size });

void test("the sizes are T3's: 80 MB of images together, 2 GB for one file, and no empty file", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true }));
  const MB = 1024 * 1024;
  await pickFiles(sized("most.zip", "application/zip", 2048 * MB), sized("over.zip", "application/zip", 2048 * MB + 1), sized("none.zip", "application/zip", 0));
  assert.deepEqual(toasts.splice(0), ["over.zip is larger than 2048 MB.", "none.zip is empty."]);
  assert.ok(text().includes("most.zip"));
  await pickFiles(...Array.from({ length: 9 }, (_, index) => sized(`p${index}.png`, "image/png", 10 * MB)));
  assert.deepEqual(toasts.splice(0), ["The images of one message can have up to 80 MB together."]);
  assert.ok(document.body.innerHTML.includes("p7.png"));
  assert.ok(!document.body.innerHTML.includes("p8.png"));
});

void test("an image above 10 MB is made smaller before it can go, and one that cannot fit is not attached", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true }));
  const MB = 1024 * 1024;
  // Fakes of the browser's decoder and canvas, and of `arrayBuffer`, which jsdom does not have.
  dom.window.Blob.prototype.arrayBuffer ??= async () => new ArrayBuffer(0);
  let open = () => {};
  let written = new dom.window.Blob(["small"], { type: "image/webp" });
  Object.assign(globalThis, {
    createImageBitmap: () => new Promise((resolve) => (open = () => resolve({ width: 900, height: 600, close() {} }))),
    OffscreenCanvas: class {
      getContext = () => ({ drawImage() {} });
      convertToBlob = async () => written;
    },
  });
  try {
    await pickFiles(sized("huge.png", "image/png", 50 * MB + 1));
    assert.deepEqual(toasts.splice(0), ["huge.png is too large to attach, even after compression."]);
    assert.ok(!document.body.innerHTML.includes("huge.png"));

    await pickFiles(sized("large.gif", "image/gif", 11 * MB));
    assert.ok(document.body.innerHTML.includes("large.gif"));
    assert.equal(button("Send")!.disabled, true, "the message waits for the image");
    await act(async () => open());
    await settle();
    assert.deepEqual(toasts, []);
    await press("Send");
    assert.equal(called("movedChat/addFile").length, 0);
    const [, message] = called("movedChat/send").at(-1) as [string, { attachments: unknown }];
    assert.deepEqual(message.attachments, [{ name: "large.webp", mimeType: "image/webp", data: btoa("small") }]);

    written = Object.defineProperty(written, "size", { value: 11 * MB });
    await pickFiles(sized("wide.gif", "image/gif", 11 * MB));
    await act(async () => open());
    await settle();
    assert.deepEqual(toasts.splice(0), ["wide.gif is too large to attach, even after compression."]);
    assert.ok(!document.body.innerHTML.includes("wide.gif"));
  } finally {
    Reflect.deleteProperty(globalThis, "createImageBitmap");
    Reflect.deleteProperty(globalThis, "OffscreenCanvas");
  }
});

void test("too many files on one message say the limit", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: true }));
  await pickFiles(...Array.from({ length: 101 }, (_, index) => new File(["x"], `f${index}.zip`)));
  assert.equal(toasts.length, 1);
  assert.ok(text().includes("f99.zip"));
  assert.ok(!text().includes("f100.zip"));
});

void test("the user can stop the agent there only while it works", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  await press("Open there");
  await send("movedChat/watch", there({ canAnswer: false }));
  assert.equal(button("Stop"), undefined);
  await send("movedChat/watch", there({ canAnswer: true }));
  answers["movedChat/stop"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await press("Stop");
  assert.ok(text().includes("The agent did not stop. Try again."));
  assert.ok(!text().includes("raw engine text"));
  delete answers["movedChat/stop"];
  await press("Stop");
  assert.deepEqual(called("movedChat/stop"), [[CHAT], [CHAT]]);
  assert.ok(!text().includes("The agent did not stop."));
  await send("movedChat/watch", there({ canAnswer: true, working: false }));
  assert.equal(button("Stop"), undefined);
});

void test("a chat that moved before opens there only with the button", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  assert.equal(lines.has("movedChat/watch"), false);
  await press("Open there");
  await send("movedChat/watch", there());
  assert.ok(text().includes("Hello from there"));
});

void test("a chat there that does not load says why, and can load again", async () => {
  await show();
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  answers["movedChat/watch"] = () => json({ code: "refused", message: "raw engine text", reason: "offline" }, 409);
  await press("Open there");
  assert.ok(text().includes("The other computer is not connected."), text());
  assert.ok(!text().includes("raw engine text"));
  delete answers["movedChat/watch"];
  await press("Try again");
  await send("movedChat/watch", there());
  assert.ok(text().includes("Hello from there"));
});

void test("a chat from another computer shows its limit until the user removes it", async () => {
  answers["handoff/limit"] = () => "read-only";
  await show();
  assert.ok(text().includes("The most it may do here: Read only."), text());
  answers["handoff/adopt"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await press("Remove the limit");
  assert.ok(text().includes("This chat came from another computer"));
  assert.equal(toasts.length, 1);
  delete answers["handoff/adopt"];
  await press("Remove the limit");
  assert.deepEqual(called("handoff/adopt"), [[CHAT], [CHAT]]);
  assert.ok(!text().includes("This chat came from another computer"));
});

type Request = ChatStreamEvents["agent_request"];
const asked = {
  id: "req-1",
  chat_id: CHAT,
  kind: "handoff",
  status: "pending",
  answerable: true,
  reason: "The studio has the big disk.",
  environment_id: "env-a",
} as unknown as Request;
const card = async (request: Request) => {
  await act(async () => view.render(<HandoffRequestCard request={request} />));
  await settle();
};
const checked = () => document.querySelector<HTMLInputElement>('input[type="radio"]:checked')?.closest("label")?.textContent ?? "";

void test("the agent's request suggests its computer, and Move answers it", async () => {
  answers["handoff/options"] = () => options;
  await card(asked);
  assert.ok(text().includes("The studio has the big disk."));
  assert.ok(checked().includes("Studio"), text());
  await press("Move");
  assert.deepEqual(called("handoff/start"), [[CHAT, "env-a", "p-1", "req-1"]]);
  assert.ok(text().includes("You agreed to the move to Studio."));
  assert.equal(button("Move"), undefined);
});

void test("a policy without linked computers leaves the agent's request without a move", async () => {
  answers["managedPolicy/get"] = () => NO_LINKS;
  answers["handoff/options"] = () => options;
  await card({ ...asked, id: "req-policy" } as Request);
  assert.ok(text().includes("Acme does not allow linked computers."), text());
  assert.equal(button("Move")!.disabled, true);
  assert.equal(Boolean(button("Paste a code")), false);
  await press("Move");
  assert.deepEqual(called("handoff/start"), []);
});

void test("an answered request keeps its answer after the card mounts again", async () => {
  const remounted = { ...asked, id: "req-remount" } as Request;
  answers["handoff/options"] = () => options;
  await card(remounted);
  await press("Move");
  assert.ok(text().includes("You agreed to the move to Studio."));
  await act(async () => view.unmount());
  view = createRoot(host);
  // The turn is over, so the chat still gives the request as it was. The engine knows the answer.
  answers["requests/read"] = () => ({ ...remounted, status: "accepted", answerable: false, name: "Studio" });
  await card(remounted);
  assert.ok(text().includes("You agreed to the move to Studio."), text());
  assert.equal(button("Move"), undefined);
});

void test("a request that was answered in another window shows that answer at mount", async () => {
  answers["handoff/options"] = () => options;
  answers["requests/read"] = () => ({ ...asked, id: "req-other", status: "declined", answerable: false });
  await card({ ...asked, id: "req-other" } as Request);
  assert.deepEqual(called("requests/read"), [[CHAT, "req-other"]]);
  assert.ok(text().includes("The chat stayed here."), text());
  assert.equal(button("Move"), undefined);
});

void test("a request whose state does not load stays open to answer", async () => {
  answers["handoff/options"] = () => options;
  answers["requests/read"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await card({ ...asked, id: "req-unread" } as Request);
  assert.ok(button("Move"));
  assert.ok(!text().includes("raw engine text"));
});

void test("a computer that cannot take the chat is not chosen, and Not now declines", async () => {
  answers["handoff/options"] = () => options;
  answers["requests/declineHandoff"] = () => ({ ...asked, status: "declined", answerable: false });
  await card({ ...asked, environment_id: "env-b" } as Request);
  assert.equal(checked(), "");
  assert.equal(button("Move")?.disabled, true);
  await press("Not now");
  assert.deepEqual(called("requests/declineHandoff"), [[CHAT, "req-1"]]);
  assert.ok(text().includes("The chat stayed here."));
});

void test("a refused move keeps the request open and says why", async () => {
  answers["handoff/options"] = () => options;
  answers["handoff/start"] = () => json({ code: "refused", message: "raw engine text", reason: "conflicts" }, 409);
  await card(asked);
  await press("Move");
  assert.ok(text().includes("The code has merge conflicts."), text());
  assert.ok(button("Not now"));
  assert.ok(!text().includes("raw engine text"));
});

void test("a request that closed while its card was open shows that after a refused answer, and no error", async () => {
  const refused = () => json({ code: "refused", message: "raw engine text", reason: "already_answered" }, 409);
  answers["handoff/options"] = () => options;
  answers["requests/declineHandoff"] = refused;
  answers["handoff/start"] = refused;
  for (const label of ["Not now", "Move"]) {
    const removed = { ...asked, id: `req-removed-${label}` } as Request;
    answers["requests/read"] = () => removed;
    await card(removed);
    answers["requests/read"] = () => ({ ...removed, status: "cancelled", answerable: false });
    await press(label);
    assert.ok(text().includes("This request ended."), text());
    assert.equal(button(label), undefined);
    await act(async () => view.unmount());
    view = createRoot(host);
  }
});

void test("a refused answer keeps its error when the request does not load again", async () => {
  answers["handoff/options"] = () => options;
  answers["handoff/start"] = () => json({ code: "refused", message: "raw engine text", reason: "conflicts" }, 409);
  answers["requests/read"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await card({ ...asked, id: "req-unread-again" } as Request);
  await press("Move");
  assert.equal(called("requests/read").length, 2);
  assert.ok(text().includes("The code has merge conflicts."), text());
  assert.ok(button("Not now"));
});

void test("a request without a linked computer links one from the card, and an old request reads nothing", async () => {
  answers["handoff/options"] = () => ({ ...options, computers: [] });
  await card(asked);
  assert.ok(text().includes("Paste a code from the other computer."), text());
  answers["computerLinks/connect"] = () => ({ environmentId: "env-a", name: "Studio" });
  await press("Paste a code");
  await type("Link code", "skynet-link:abc");
  answers["handoff/options"] = () => options;
  await press("Connect");
  assert.deepEqual(called("computerLinks/connect"), [["skynet-link:abc"]]);
  assert.equal(called("handoff/options").length, 2);
  assert.ok(text().includes("Studio"), text());
  assert.ok(!document.body.innerHTML.includes("skynet-link:abc"), "no part of the page keeps the code");
  calls.length = 0;
  await card({ ...asked, id: "req-0", status: "cancelled", answerable: false } as Request);
  assert.ok(text().includes("This request ended."));
  assert.deepEqual(calls, []);
});
