/* The copy rows and the note of a prompt link, connected. linked-parts.render.test.ts runs it through jiti. */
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

const env = { apiUrl: "http://127.0.0.1:1", localMode: true, hostedAppUrl: "https://site.example" };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = env;
const engine = { state: "ready", fails: false };
/** Holds back the next answer of the engine state until the test calls it. */
let held: { answer?: () => void } | null = null;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  if (!String(input).includes("/local/engine/status")) throw new Error(`unexpected request ${input}`);
  const { state, fails } = engine;
  const hold = held;
  held = null;
  if (hold) await new Promise<void>((resolve) => (hold.answer = resolve));
  if (fails) throw new TypeError("no answer");
  return Response.json({ state });
}) as typeof fetch;
dom.window.HTMLElement.prototype.scrollIntoView = () => {};

const copied: string[] = [];
Object.defineProperty(dom.window.navigator, "clipboard", {
  value: { writeText: async (text: string) => void copied.push(text) },
});

const { createRoot } = await import("react-dom/client");
const { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } = await import(
  "@/shared/ui/primitives/dropdown-menu"
);
const { CopyPromptLink } = await import("./CopyPromptLink");
const { LinkedDraftNote } = await import("./LinkedDraftNote");
const { linkedDraft, markLinkedDraft } = await import("../link-note");
const { draftLinks, showLinkDraft } = await import("../copy-link");
const { linkedModel, linkModelNames } = await import("../linked-model");
const { readPromptLink } = await import("../prompt-link");
const { msg } = await import("@/shared/lib/messages");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");

const roots: Array<() => Promise<void>> = [];
const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 20)));
async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = async (next: React.ReactElement) => {
    await React.act(async () => root.render(next));
    await settle();
  };
  await render(node);
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return render;
}
const named = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role=menuitem]")].find(
    (e) => (e.getAttribute("aria-label") ?? e.textContent) === name,
  );
const click = async (name: string) => {
  const target = named(name);
  assert.ok(target, `no control "${name}"`);
  await React.act(async () => target.click());
  await settle();
};

afterEach(async () => {
  while (roots.length) await roots.pop()!();
  sessionStorage.clear();
  engine.state = "ready";
  engine.fails = false;
  copied.length = 0;
});
after(() => dom.window.close());

const menu = (prompt: string) => (
  <DropdownMenu open>
    <DropdownMenuTrigger />
    <DropdownMenuContent>
      <CopyPromptLink prompt={prompt} repo="acme/site" model="codex-cli/gpt-5" />
    </DropdownMenuContent>
  </DropdownMenu>
);

/** The page asks again after two seconds while it does not know the state. */
const nextPoll = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 2_300)));

// This runs first: the page remembers a ready engine.
void test("no copy row shows while the engine is off", async () => {
  engine.state = "off";
  await mount(menu("Fix the header"));
  assert.equal(document.querySelectorAll("[role=menuitem]").length, 0);
});

void test("the copy row shows after a failed first read", async () => {
  engine.fails = true;
  await mount(menu("Fix the header"));
  assert.equal(document.querySelectorAll("[role=menuitem]").length, 0);
  engine.fails = false;
  await nextPoll();
  assert.ok(named(msg("prompt_links.copy_context")));
});

void test("a failed read keeps the copy row, and the next answer counts", async () => {
  await mount(menu("Fix the header"));
  assert.ok(named(msg("prompt_links.copy_context")));
  engine.fails = true;
  await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await settle();
  assert.ok(named(msg("prompt_links.copy_context")));
  engine.fails = false;
  engine.state = "off";
  await nextPoll();
  assert.equal(document.querySelectorAll("[role=menuitem]").length, 0);
});

void test("the copy row shows when an engine that starts is ready, with no other reader", async () => {
  engine.state = "starting";
  await mount(menu("Fix the header"));
  assert.equal(document.querySelectorAll("[role=menuitem]").length, 0);
  engine.state = "ready";
  await nextPoll();
  assert.ok(named(msg("prompt_links.copy_context")));
});

void test("a late answer of an older read does not hide the copy row", async () => {
  const first: { answer?: () => void } = {};
  held = first;
  engine.state = "off";
  await mount(menu("Fix the header"));
  engine.state = "ready";
  await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await settle();
  assert.ok(named(msg("prompt_links.copy_context")));
  first.answer!();
  await settle();
  assert.ok(named(msg("prompt_links.copy_context")));
});

void test("the copy row puts a link with the draft in the clipboard, after the #", async () => {
  await mount(menu("Fix the header"));
  await click(msg("prompt_links.copy_context"));
  const link = new URL(copied[0]!);
  assert.equal(link.origin, "https://site.example", "not the address of this app, which works on this computer only");
  assert.equal(link.search, "");
  const read = JSON.stringify(readPromptLink(link.hash));
  assert.match(read, /Fix the header/);
  assert.match(read, /acme\/site/);
  assert.match(read, /"cli":"Codex/);
  assert.match(read, /"model":"GPT/i);
});

void test("the note shows for a link's draft until it is closed", async () => {
  markLinkedDraft();
  const render = await mount(<LinkedDraftNote chat={null} draft="" />);
  assert.equal(document.body.textContent, "");
  await render(<LinkedDraftNote chat={null} draft="Fix it" />);
  assert.ok(document.querySelector("button"));
  await React.act(async () => document.querySelector("button")!.click());
  assert.equal(document.body.textContent, "");
  assert.equal(linkedDraft(), null);
});

void test("the note goes away when the draft is sent, and never shows in another chat or for a typed draft", async () => {
  markLinkedDraft();
  const render = await mount(<LinkedDraftNote chat={null} draft="Fix it" />);
  await render(<LinkedDraftNote chat="other" draft="Fix it" />);
  assert.equal(document.body.textContent, "");
  await render(<LinkedDraftNote chat={null} draft="" />);
  await render(<LinkedDraftNote chat={null} draft="Typed" />);
  assert.equal(document.body.textContent, "");
  assert.equal(linkedDraft(), null);
});

void test("the draft of a link into an open chat has its note in that chat only", async () => {
  markLinkedDraft({}, "c1");
  const render = await mount(<LinkedDraftNote chat={null} draft="Typed" />);
  assert.equal(document.body.textContent, "");
  await render(<LinkedDraftNote chat="c1" draft="Fix it" />);
  assert.ok(document.body.textContent!.includes(msg("prompt_links.note")));
  await render(<LinkedDraftNote chat="c2" draft="Typed" />);
  assert.equal(document.body.textContent, "");
  assert.equal(linkedDraft(), "c1");
});

void test("the app search gets the links of the draft on screen", () => {
  assert.equal(draftLinks(), null);
  showLinkDraft({ prompt: "  ", repo: "acme/site" });
  assert.equal(draftLinks(), null);
  showLinkDraft({ prompt: "Fix it", repo: "acme/site", model: "codex-cli/gpt-5" });
  const { plain, full } = draftLinks()!;
  assert.deepEqual(readPromptLink(new URL(plain).hash), {
    ok: true,
    prompt: { text: "Fix it", hidden: 0, repo: undefined, cli: undefined, model: undefined },
  });
  assert.match(full, /repo=acme%2Fsite/);
  showLinkDraft(null);
  assert.equal(draftLinks(), null);
});

void test("a link finds its model by the names of the menu", () => {
  const models = ["claude-code/opus", "codex-cli/gpt-5", "codex-cli/gpt-5-mini"].map((value) => ({ value }));
  for (const { value } of models) assert.equal(linkedModel(models, linkModelNames(value)), value);
  const { cli } = linkModelNames("codex-cli/gpt-5");
  assert.equal(linkedModel(models, { cli }), "codex-cli/gpt-5");
  assert.equal(linkedModel(models, { cli, model: "Gone" }), null);
  assert.equal(linkedModel(models, { model: linkModelNames("codex-cli/gpt-5").model }), null, "the CLI must match too");
});
