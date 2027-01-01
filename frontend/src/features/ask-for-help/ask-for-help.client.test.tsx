/*
 * Mounts the help dialog's host in jsdom with a fake preload bridge, router, panel and server.
 * ask-for-help.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { msg } from "@/shared/lib/messages";
import type { HelpKind } from "./types";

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
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const root = `${process.cwd()}/src/`;
const jiti = createJiti(import.meta.url, {
  jsx: { runtime: "classic" },
  alias: { "@/": root },
  moduleCache: true,
});
function stub(id: string, exports: Record<string, unknown>) {
  const resolved = jiti.resolve(id);
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module as (typeof jiti.cache)[string];
}

let place = { path: "/chat", query: "" };
const pushed: string[] = [];
const queued: unknown[] = [];
stub("react", React as unknown as Record<string, unknown>);
stub("next/navigation", {
  useRouter: () => ({ push: (href: string) => pushed.push(href) }),
  usePathname: () => place.path,
  useSearchParams: () => new URLSearchParams(place.query),
});
stub("@/features/agent-panel", {
  getConversation: async (id: string) => ({
    messages: [
      { role: "user", content: `secret-token in ${id}` },
      { role: "assistant", content: "hidden", hidden: true },
    ],
  }),
  newChatHref: () => "/chat?new=1",
  queueAgentPrompt: (prompt: unknown) => queued.push(prompt),
  useGeneralistPanelStateOptional: () => ({ activeChatId: "chat-1" }),
});

let account = "claude";
let makerError: string | null = null;
const asked: unknown[][] = [];
/** What the engine does with a request to prepare the check of a problem. */
let prepare: () => unknown = () => ({ prompt: "Read /engine/triage first." });
class EngineError extends Error {
  reason = makerError;
  constructor(readonly code = "failed") {
    super("raw engine text");
  }
}
stub("@/features/local-engine/chats", { knownEngineChat: () => ({ model: { account } }) });
stub("@/features/local-runtime", {
  providerOfEngineAccount: (id: string) => (id.startsWith("codex") ? "codex-cli" : id),
});
stub("@/features/local-engine", {
  EngineError,
  engineCall: async (...args: unknown[]) => {
    asked.push(args);
    if (args[0] === "triage") return prepare();
    if (makerError) throw new EngineError();
    return { id: "openai-7" };
  },
});

let answer: () => Response | Promise<Response> = () => Response.json({}, { status: 404 });
interface Post {
  url: string;
  body: { message: string; attachments: Array<{ label: string; content: string }> };
}
const posts: Post[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  posts.push({ url: String(input), body: JSON.parse(String(init?.body)) });
  return answer();
}) as typeof fetch;

const { act } = React;
const { createRoot } = await import("react-dom/client");
const { HelpHost } = await jiti.import<{ HelpHost: React.ComponentType }>("./components/HelpHost.tsx");
const { openHelp } = await jiti.import<{ openHelp: (kind: HelpKind) => void }>("./lib/open-help.ts");

const host = document.body.appendChild(document.createElement("div"));
let view = createRoot(host);
const render = () => act(async () => view.render(<HelpHost />));
const settle = () => act(async () => void (await new Promise((done) => setTimeout(done, 20))));
const open = async (kind: "agent" | "feedback") => {
  await render();
  await act(async () => openHelp(kind));
  await settle();
};
const field = () => document.querySelector("textarea");
const type = (text: string) =>
  act(async () => {
    const area = field()!;
    Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value")!.set!.call(area, text);
    area.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
const press = async (text: string) => {
  const button = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === text);
  assert.ok(button, `no button "${text}"`);
  await act(async () => button.click());
  await settle();
};
const box = (label: string) =>
  document.querySelector<HTMLElement>(`[role="checkbox"][aria-label="${label}"], input[aria-label="${label}"]`);
const checked = (element: HTMLElement | null) =>
  element?.getAttribute("aria-checked") === "true" || (element as HTMLInputElement | null)?.checked === true;

beforeEach(() => {
  place = { path: "/chat", query: "" };
  (window as unknown as { skynetDesktop: unknown }).skynetDesktop = {
    helpDetails: async () => ({ version: "1.2.3", system: "macOS 27", log: "line one" }),
    cleanForHelp: async (text: string) => text.replaceAll("secret-token", "[removed]"),
  };
});
afterEach(async () => {
  await act(async () => view.unmount());
  view = createRoot(host);
  account = "claude";
  makerError = null;
  prepare = () => ({ prompt: "Read /engine/triage first." });
  asked.length = posts.length = pushed.length = queued.length = 0;
});
after(() => dom.window.close());

void test("the open chat is offered clean and is not attached by default", async () => {
  await open("feedback");
  assert.equal(checked(box(msg("ask_for_help.item_system"))), true);
  // The names of projects and folders can be in the log.
  assert.equal(checked(box(msg("ask_for_help.item_log"))), false);
  assert.ok(box(msg("ask_for_help.item_chat")));
  assert.equal(checked(box(msg("ask_for_help.item_chat"))), false);
  assert.match(document.body.textContent!, /\[removed\] in chat-1/);
  assert.doesNotMatch(document.body.textContent!, /secret-token|hidden/);
});

void test("a server without the route gives an honest error and keeps the text", async () => {
  answer = () => Response.json({ detail: "Not Found" }, { status: 404 });
  await open("feedback");
  await type("The list is slow");
  await press(msg("ask_for_help.feedback_submit"));
  assert.match(posts[0]!.url, /\/local\/hosted\/feedback$/);
  assert.equal(posts[0]!.body.message, "The list is slow");
  assert.deepEqual(
    posts[0]!.body.attachments.map((item) => item.content),
    ["Skynet 1.2.3\nmacOS 27"],
  );
  assert.ok(document.body.textContent!.includes(msg("ask_for_help.failed_unavailable")));
  assert.ok(!document.body.textContent!.includes("Not Found"));
  assert.equal(field()!.value, "The list is slow");

  answer = () => Response.json({ reference: "FB-123" }, { status: 201 });
  await act(async () => box(msg("ask_for_help.item_log"))!.click());
  await press(msg("ask_for_help.retry"));
  assert.equal(posts.length, 2);
  assert.deepEqual(
    posts[1]!.body.attachments.map((item) => item.content),
    ["Skynet 1.2.3\nmacOS 27", "line one"],
  );
  assert.ok(document.body.textContent!.includes("FB-123"));
});

for (const [status, code, key] of [
  [409, "hosted_link.not_linked", "ask_for_help.failed_sign_in"],
  [403, "desktop_link.forbidden", "ask_for_help.failed_unavailable"],
  [503, "accounts.email_delivery_unavailable", "ask_for_help.failed_unavailable"],
  [503, "hosted_link.unreachable", "ask_for_help.failed_unreachable"],
  [425, "accounts.email_delivery_unavailable", "ask_for_help.failed_pending"],
  [429, "rate_limit.exceeded", "ask_for_help.failed_too_many"],
  [422, "", "ask_for_help.failed_too_long"],
  [500, "", "ask_for_help.failed_server"],
] as const)
  void test(`a ${status} ${code || "answer"} shows its own next step`, async () => {
    answer = () => Response.json({ code, detail: "raw text" }, { status });
    await open("feedback");
    await type("Hello");
    await press(msg("ask_for_help.feedback_submit"));
    assert.ok(document.body.textContent!.includes(msg(key)));
    assert.equal(field()!.value, "Hello");
  });

void test("without the app's cleaner only the user's text is sent", async () => {
  (window as unknown as { skynetDesktop: unknown }).skynetDesktop = undefined;
  await open("feedback");
  assert.ok(document.body.textContent!.includes(msg("ask_for_help.attached_none")));
});

void test("an agent gets the prompt only after the new chat is open", async () => {
  await open("agent");
  await type("The app froze");
  assert.deepEqual(asked, [], "the engine does nothing before the user starts it");
  await press(msg("ask_for_help.agent_submit"));
  assert.deepEqual(asked, [["triage", "prepare", { version: "1.2.3", os: "macOS 27" }]]);
  assert.deepEqual(pushed, ["/chat?new=1"]);
  assert.equal(posts.length, 0);
  // The old chat is still on the screen: nothing may go to it.
  await render();
  assert.deepEqual(queued, []);
  place = { path: "/chat", query: "new=1" };
  await render();
  assert.deepEqual(queued, []);
  place = { path: "/chat", query: "" };
  await render();
  assert.equal(queued.length, 1);
  assert.match(String(queued[0]), /^Read \/engine\/triage first\.[\s\S]*The app froze[\s\S]*Skynet 1\.2\.3[\s\S]*line one/);
  assert.doesNotMatch(String(queued[0]), /in chat-1/);
});

/** Goes through the new-chat link as the router does, and gives the text that the new chat got. */
const arrive = async () => {
  place = { path: "/chat", query: "new=1" };
  await render();
  place = { path: "/chat", query: "" };
  await render();
  return String(queued[0]);
};

for (const [name, setUp] of [
  ["the engine is off", () => void (prepare = () => { throw new EngineError("disconnected"); })],
  ["the page is not in the app", () => void ((window as unknown as { skynetDesktop: unknown }).skynetDesktop = undefined)],
] as const)
  void test(`the agent still gets Skynet's own prompt when ${name}`, async () => {
    setUp();
    await open("agent");
    await type("The app froze");
    await press(msg("ask_for_help.agent_submit"));
    const text = await arrive();
    assert.ok(text.startsWith(msg("ask_for_help.agent_prompt")), text);
    assert.match(text, /The app froze/);
  });

void test("an engine that cannot prepare the check opens no chat and keeps the text", async () => {
  prepare = () => { throw new EngineError(); };
  await open("agent");
  await type("The app froze");
  await press(msg("ask_for_help.agent_submit"));
  assert.ok(document.body.textContent!.includes(msg("ask_for_help.agent_failed")));
  assert.ok(!document.body.textContent!.includes("raw engine text"));
  assert.equal(field()!.value, "The app froze");
  assert.deepEqual(pushed, []);
  prepare = () => ({ prompt: "Read it." });
  await press(msg("ask_for_help.retry"));
  assert.deepEqual(pushed, ["/chat?new=1"]);
});

void test("a dialog that the user closed opens no chat when the engine is ready later", async () => {
  let ready: (value: unknown) => void = () => {};
  prepare = () => new Promise((done) => (ready = done));
  await open("agent");
  await type("The app froze");
  await press(msg("ask_for_help.agent_submit"));
  await act(async () => {
    document.activeElement!.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
    );
  });
  await settle();
  assert.equal(field(), null);
  await act(async () => ready({ prompt: "late" }));
  await settle();
  assert.deepEqual(pushed, []);
});

void test("a report goes to OpenAI only from a Codex chat, after the choice that names the logs", async () => {
  await open("feedback");
  assert.ok(!document.body.textContent!.includes(msg("ask_for_help.receiver_maker")));
  await act(async () => view.unmount());
  view = createRoot(host);

  account = "codex-a1";
  await open("feedback");
  await type("It stops");
  assert.ok(!document.body.textContent!.includes(msg("ask_for_help.maker_logs")));
  await press(msg("ask_for_help.receiver_maker"));
  assert.ok(document.body.textContent!.includes(msg("ask_for_help.maker_logs")));
  assert.equal(box(msg("ask_for_help.item_system")), null);
  assert.deepEqual(asked, []);

  makerError = "no_session";
  await press(msg("ask_for_help.maker_submit"));
  assert.ok(document.body.textContent!.includes(msg("ask_for_help.maker_no_session")));
  assert.equal(field()!.value, "It stops");

  makerError = null;
  await press(msg("ask_for_help.maker_submit"));
  assert.deepEqual(asked.at(-1), ["requests", "sendToMaker", "chat-1", "It stops"]);
  assert.ok(document.body.textContent!.includes("openai-7"));
  assert.equal(posts.length, 0);
});
