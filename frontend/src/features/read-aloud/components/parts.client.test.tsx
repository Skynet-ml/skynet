/* The reply button, the bar and the settings rows with a fake voice. parts.render.test.ts runs it through jiti. */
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

const env = { apiUrl: "http://127.0.0.1:1", localMode: true };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = env;
const engine = { state: "ready" };
globalThis.fetch = (async (input: RequestInfo | URL) => {
  if (!String(input).includes("/local/engine/status")) throw new Error(`unexpected request ${input}`);
  return Response.json({ state: engine.state });
}) as typeof fetch;
dom.window.HTMLElement.prototype.scrollIntoView = () => {};

class Utterance {
  onstart = () => {};
  onboundary = (_event: { name: string; charIndex: number }) => {};
  onend = () => {};
  onerror = () => {};
  constructor(readonly text: string) {}
}
Object.assign(globalThis, { SpeechSynthesisUtterance: Utterance });
const spoken: Utterance[] = [];
Object.assign(dom.window, {
  speechSynthesis: {
    getVoices: () => [
      { voiceURI: "v", name: "Local voice", lang: "en-US", localService: true, default: true },
    ],
    speak: (utterance: Utterance) => {
      spoken.push(utterance);
      utterance.onstart();
    },
    cancel() {},
    pause() {},
    resume() {},
    addEventListener() {},
    removeEventListener() {},
  },
});
// jsdom has no highlights and no caret at a point.
const marks = new Map<string, Range[]>();
Object.assign(globalThis, {
  CSS: { escape: (text: string) => text, highlights: marks },
  Highlight: class {
    constructor(...ranges: Range[]) {
      return ranges as never;
    }
  },
});
const marked = (name: string) => marks.get(`read-aloud-${name}`)?.map(String).join("|");

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ReadAloudDock, ReadAloudRows, renderReadAloud } = await import("./ReadAloudParts");
const { changeReadAloudSettings, reader } = await import("../store");
const { msg } = await import("@/shared/lib/messages");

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
  localStorage.clear();
  engine.state = "ready";
  spoken.length = 0;
});
after(() => dom.window.close());

const page = (...replies: string[]) => (
  <TooltipProvider>
    {replies.map((content) => (
      <div key={content}>{renderReadAloud({ role: "assistant", content } as never)}</div>
    ))}
    <ReadAloudDock />
  </TooltipProvider>
);
const START = () => msg("read_aloud.button_idle");
const bar = () => document.querySelector(`[aria-label="${msg("read_aloud.bar")}"]`);

// This runs first: the page remembers a ready engine.
void test("nothing shows while the engine is off", async () => {
  engine.state = "off";
  changeReadAloudSettings({ enabled: true });
  await mount(page("Hello"));
  await mount(<ReadAloudRows />);
  assert.equal(document.body.textContent, "");
  assert.equal(document.querySelector("button"), null);
});

void test("the button reads its reply, the bar shows, and stop ends both", async () => {
  changeReadAloudSettings({ enabled: true });
  await mount(page("Hello there", "Second"));
  assert.equal(bar(), null);
  await click(START());
  assert.match(spoken.map((u) => u.text).join(" "), /Hello there/);
  assert.ok(bar());
  await click(msg("read_aloud.stop"));
  assert.equal(bar(), null);
  assert.equal(reader.reading().id, null);
});

void test("a reply that leaves the page stops its reading", async () => {
  changeReadAloudSettings({ enabled: true });
  const render = await mount(page("Hello"));
  await click(START());
  await render(page());
  assert.equal(reader.reading().id, null);
});

void test("with the setting off no button shows, and the settings row turns it on", async () => {
  changeReadAloudSettings({ enabled: false });
  await mount(page("Hello"));
  assert.equal(named(START()), undefined);
  await mount(
    <TooltipProvider>
      <ReadAloudRows />
    </TooltipProvider>,
  );
  const toggle = document.querySelector<HTMLElement>("[role=switch]");
  assert.ok(toggle);
  await React.act(async () => toggle.click());
  await settle();
  assert.ok(named(START()));
});

void test("the settings play a sample of the voice and stop it", async () => {
  changeReadAloudSettings({ enabled: true });
  await mount(
    <TooltipProvider>
      <ReadAloudRows />
    </TooltipProvider>,
  );
  const before = spoken.length;
  await click(msg("read_aloud.sample"));
  assert.equal(spoken[before]?.text, msg("read_aloud.sample_text"));
  await click(msg("read_aloud.sample_stop"));
  assert.equal(reader.reading().id, null);
  assert.ok(named(msg("read_aloud.sample")));
});

void test("the reply marks the piece and the word, and a click on a word reads from there", async () => {
  changeReadAloudSettings({ enabled: true });
  const content = "One two three. Four five.";
  await mount(
    <TooltipProvider>
      <div data-agent-reply="">
        <p>
          {"One "}
          <b>{"two"}</b>
          {" three. Four five."}
        </p>
        {renderReadAloud({ role: "assistant", content } as never)}
      </div>
      <ReadAloudDock />
    </TooltipProvider>,
  );
  await click(START());
  assert.equal(marked("piece"), "One two three.");
  assert.equal(marked("word"), undefined);
  await React.act(async () => spoken.at(-1)!.onboundary({ name: "word", charIndex: 4 }));
  assert.equal(marked("word"), "two");

  const text = document.querySelector("p")!.lastChild!;
  Object.assign(document, {
    caretRangeFromPoint: () => ({
      startContainer: text,
      startOffset: text.textContent!.indexOf("five") + 1,
    }),
  });
  await React.act(async () => document.querySelector<HTMLElement>("p")!.click());
  assert.equal(spoken.at(-1)!.text, "five.");
  assert.equal(marked("piece"), "Four five.");
  assert.equal(marked("word"), "five.");
  await click(msg("read_aloud.stop"));
  assert.equal(marks.size, 0);
});
