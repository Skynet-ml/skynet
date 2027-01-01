/* The first model of a new chat, on a fake engine. use-new-chat-model.render.test.ts runs it through jiti. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/new",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // next-auth's channel keeps the process alive after the last test.
  BroadcastChannel: undefined,
  // The tooltip measures its trigger; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://api.test", localMode: true };

type Choice = { account: string; model: string } | null;
let standard: Choice = null;
let state = "ready";
/** What the engine says for a new chat, by folder ("" without one). Without an entry the call fails. */
type Start = { model: Choice; usedUp: { account: string; resetsAt: string | null } | null };
let starts: Record<string, Start | Promise<Start>> = {};
let asked: unknown[][] = [];
let projectDefault: Choice = null;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = String(input).replace("http://api.test", "");
  if (path === "/local/engine/status") return Response.json({ state });
  if (path.endsWith("/models/preferences")) return Response.json({ result: { favorites: [], defaultModel: standard } });
  if (path.endsWith("/models/listClis"))
    return Response.json({ result: [{ account: "codex", installed: true, models: [{ id: "gpt", name: "GPT", options: [] }] }] });
  if (path.endsWith("/models/setDefault")) {
    const { args } = JSON.parse(String(init?.body)) as { args: Choice[] };
    standard = args[0] ?? null;
    return Response.json({ result: null });
  }
  if (path.endsWith("/models/forNewChat")) {
    const { args = [] } = JSON.parse(String(init?.body)) as { args?: string[] };
    asked.push(args);
    const start = starts[args[0] ?? ""];
    if (start) return Response.json({ result: await start });
  }
  if (path.endsWith("/projects/defaultModel")) return Response.json({ result: projectDefault });
  return Response.json({ detail: "not here" }, { status: 404 });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { ToastContainer } = await import("react-toastify");
const { setDefaultModel } = await import("@/features/local-runtime/lib/engine-default-model");
const { markLinkedDraft } = await import("@/features/prompt-links");
const { linkModelNames } = await import("@/features/prompt-links/linked-model");
const { FallbackModelNote } = await import("../components/FallbackModelNote");
const { LocaleProvider } = await import("@/shared/providers");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { useNewChatModel } = await import("./use-new-chat-model");

const MODELS = ["claude-code/opus", "claude-code/haiku", "codex-cli/gpt"].map((value) => ({ value, label: value }));
type Props = { chat?: string | null; folder?: string | null; models?: typeof MODELS | null; start?: string | null };
let model: string | null = null;
let pick: (next: string | null) => void = () => {};

function Chat({ chat = "one", folder = null, models = MODELS, start = null }: Props) {
  const [current, setCurrent] = React.useState(start);
  React.useEffect(() => {
    model = current;
  });
  pick = setCurrent;
  const fallback = useNewChatModel({ chat, folder, models, model: current, choose: setCurrent });
  return (
    <LocaleProvider initialLocale="en">
      <ToastContainer />
      {fallback && <FallbackModelNote fallback={fallback} models={MODELS} onUse={setCurrent} />}
    </LocaleProvider>
  );
}

const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 30)));
let close = async () => {};
async function open(props: Props = {}) {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  const render = async (next: Props) => {
    await React.act(async () =>
      root.render(
        <React.StrictMode>
          <Chat {...next} />
        </React.StrictMode>,
      ),
    );
    await settle();
  };
  close = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  await render(props);
  return render;
}

afterEach(async () => {
  await close();
  sessionStorage.clear();
  localStorage.clear();
  standard = null;
  state = "ready";
  starts = {};
  asked = [];
  projectDefault = null;
});
after(() => dom.window.close());

void test("a new chat keeps the last pick with no default, with the engine off, and with a default that is not listed", async () => {
  await open({ start: "claude-code/haiku" });
  assert.equal(model, "claude-code/haiku");
  await close();
  standard = { account: "claudeAgent", model: "opus" };
  state = "off";
  await open({ start: "claude-code/haiku" });
  assert.equal(model, "claude-code/haiku");
  await close();
  state = "ready";
  standard = { account: "claudeAgent", model: "gone" };
  await open({ start: "claude-code/haiku" });
  assert.equal(model, "claude-code/haiku");
});

void test("each new chat starts with the default, and the user's own pick stays", async () => {
  standard = { account: "claudeAgent", model: "opus" };
  const render = await open({ start: "claude-code/haiku", models: null });
  assert.equal(model, "claude-code/haiku", "it waits for the list of models");
  await render({});
  assert.equal(model, "claude-code/opus");
  await React.act(async () => pick("claude-code/haiku"));
  await settle();
  assert.equal(model, "claude-code/haiku");
  await React.act(() => setDefaultModel("codex-cli/gpt"));
  await settle();
  assert.equal(model, "claude-code/haiku", "a new default does not replace a pick");
  await render({ chat: null });
  assert.equal(model, "claude-code/haiku");
  await render({ chat: "two" });
  assert.equal(model, "codex-cli/gpt");
});

void test("an empty chat that nobody touched follows a changed default", async () => {
  standard = { account: "claudeAgent", model: "opus" };
  await open();
  assert.equal(model, "claude-code/opus");
  await React.act(() => setDefaultModel("codex-cli/gpt"));
  await settle();
  assert.deepEqual(standard, { account: "codex", model: "gpt" });
  assert.equal(model, "codex-cli/gpt");
});

void test("the model of a prompt link wins over the default, for one chat", async () => {
  standard = { account: "claudeAgent", model: "opus" };
  markLinkedDraft(linkModelNames("codex-cli/gpt"));
  const render = await open();
  assert.equal(model, "codex-cli/gpt");
  await render({ chat: "two" });
  assert.equal(model, "claude-code/opus");
});

void test("a link with a model that is not here says so and uses the default", async () => {
  standard = { account: "claudeAgent", model: "opus" };
  markLinkedDraft({ cli: "Other CLI", model: "Fable 9" });
  await open();
  assert.equal(model, "claude-code/opus");
  assert.equal(document.querySelectorAll(".Toastify__toast").length, 1);
});

void test("after a reload the empty chat keeps the picked model, and the next new chat gets the default", async () => {
  standard = { account: "claudeAgent", model: "opus" };
  await open();
  await React.act(async () => pick("claude-code/haiku"));
  await settle();
  await close();
  const render = await open({ chat: "after-reload", start: "claude-code/haiku" });
  assert.equal(model, "claude-code/haiku");
  await render({ chat: null });
  await render({ chat: "two" });
  assert.equal(model, "claude-code/opus");
  await close();
  await open({ chat: "after-reload-two" });
  assert.equal(model, "claude-code/opus", "a default is not a pick");
});

void test("a kept model that this computer no longer lists gives the default", async () => {
  standard = { account: "claudeAgent", model: "opus" };
  await open();
  await React.act(async () => pick("claude-code/haiku"));
  await settle();
  await close();
  await open({ models: MODELS.filter(({ value }) => value !== "claude-code/haiku") });
  assert.equal(model, "claude-code/opus");
});

const opus = { account: "claudeAgent", model: "opus" };
const haiku = { account: "claudeAgent", model: "haiku" };
const gpt = { account: "codex", model: "gpt" };
const note = () => document.querySelector('[role="status"]')?.textContent ?? null;
const button = (label: string) =>
  [...document.querySelectorAll("button")].find((el) => (el.getAttribute("aria-label") ?? el.textContent) === label);

void test("a new chat starts with the model of its project, and follows the project until the user picks", async () => {
  standard = opus;
  starts = { "": { model: opus, usedUp: null }, "/work/app": { model: gpt, usedUp: null } };
  const render = await open({ folder: "/work/app" });
  assert.equal(model, "codex-cli/gpt");
  assert.equal(note(), null);
  await render({ folder: null });
  assert.equal(model, "claude-code/opus");
  assert.ok(asked.every((args) => args.length === 0 || args[0] === "/work/app"), "no folder is no argument");
  await React.act(async () => pick("claude-code/haiku"));
  await render({ folder: "/work/app" });
  assert.equal(model, "claude-code/haiku", "a pick stays in another project");
});

void test("the model of a project does not follow the chat to a project without one", async () => {
  starts = { "/work/app": { model: gpt, usedUp: null }, "/work/site": { model: null, usedUp: null } };
  const render = await open({ start: "claude-code/haiku", folder: "/work/app" });
  assert.equal(model, "codex-cli/gpt");
  await render({ start: "claude-code/haiku", folder: "/work/site" });
  assert.equal(model, "claude-code/haiku");
});

void test("a late answer for the folder that the chat left changes nothing", async () => {
  let answer: (start: Start) => void = () => {};
  starts = {
    "/work/slow": new Promise<Start>((done) => (answer = done)),
    "/work/app": { model: opus, usedUp: null },
  };
  const render = await open({ folder: "/work/slow" });
  assert.equal(model, null);
  await render({ folder: "/work/app" });
  assert.equal(model, "claude-code/opus");
  await React.act(async () => answer({ model: gpt, usedUp: { account: "claudeAgent", resetsAt: null } }));
  await settle();
  assert.equal(model, "claude-code/opus");
  assert.equal(note(), null);
});

void test("with no usage left the chat starts with the fallback model, says why, and can go back", async () => {
  standard = haiku;
  projectDefault = opus;
  const usedUp = { account: "claudeAgent", resetsAt: "2099-01-05T10:00:00Z" };
  starts = { "/work/app": { model: gpt, usedUp } };
  await open({ folder: "/work/app" });
  assert.equal(model, "codex-cli/gpt");
  assert.match(note() ?? "", /^This chat starts with codex-cli\/gpt\. Claude Code is out of usage until \w+day/);
  await React.act(async () => button("Use claude-code/opus")!.click());
  await settle();
  assert.equal(model, "claude-code/opus", "the project's own default, not the general one");
  assert.equal(note(), null);
});

void test("a closed fallback note stays closed until the account runs out again", async () => {
  standard = opus;
  starts = { "": { model: gpt, usedUp: { account: "claudeAgent", resetsAt: null } } };
  await open();
  assert.match(note() ?? "", /Claude Code is out of usage\./);
  await React.act(async () => button("Dismiss")!.click());
  assert.equal(note(), null);
  await close();
  sessionStorage.clear();
  await open({ chat: "two" });
  assert.equal(note(), null);
  starts = { "": { model: gpt, usedUp: { account: "claudeAgent", resetsAt: "2099-01-05T10:00:00Z" } } };
  await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await settle();
  assert.match(note() ?? "", /until/);
});
