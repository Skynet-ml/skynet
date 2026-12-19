/*
 * Mounts the empty chat's greeting in jsdom: it loops without end, and reduced motion stops it.
 * chat-greeting.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// CSS has no behavior in this DOM test.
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

// A reduced-motion query that a test can turn on while the greeting runs.
let reduced = false;
const reduceListeners = new Set<() => void>();
const reduceQuery = {
  get matches() {
    return reduced;
  },
  addEventListener: (_type: string, listener: () => void) => reduceListeners.add(listener),
  removeEventListener: (_type: string, listener: () => void) => reduceListeners.delete(listener),
};
const otherQuery = { matches: false, addEventListener() {}, removeEventListener() {} };
const matchMedia = (query: string) =>
  query === "(prefers-reduced-motion: reduce)" ? reduceQuery : otherQuery;

Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  // The greeting's splash state comes from the experience feature, whose index loads web components.
  customElements: dom.window.customElements,
  matchMedia,
  IS_REACT_ACT_ENVIRONMENT: true,
  // jsdom has no IntersectionObserver; here the greeting is always in view.
  IntersectionObserver: class {
    constructor(private readonly callback: (entries: Array<{ isIntersecting: boolean }>) => void) {}
    observe() {
      this.callback([{ isIntersecting: true }]);
    }
    disconnect() {}
  },
});
Object.assign(dom.window, { matchMedia });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ChatGreeting } = await import("./ChatGreeting");
const { MorphPhrase } = await import("@/shared/ui/morph-phrase");
const { endSplash } = await import("@/features/experience");

// The greeting waits for the app-load splash to leave.
endSplash("gone");
after(() => dom.window.close());
beforeEach(() => mock.timers.enable({ apis: ["setTimeout", "setInterval"] }));
afterEach(() => {
  mock.timers.reset();
  reduced = false;
  reduceListeners.clear();
});

/** Mount `node` in a new root. */
async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  return {
    container,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

/** Move the fake clock `ms` forward inside act, in small steps. */
async function wait(ms: number) {
  // A timer set inside a tick starts from the tick's end, so one long tick would skip the
  // intervals that the timers start, and the re-render's new timers would start late.
  for (let left = ms; left > 0; left -= 50) {
    await React.act(async () => {
      mock.timers.tick(Math.min(50, left));
    });
  }
}

/** Turn reduced motion on and tell the listeners, as the browser does. */
async function reduceMotion() {
  await React.act(async () => {
    reduced = true;
    reduceListeners.forEach((listener) => listener());
  });
}

/** True when the greeting fades out. */
const fading = (container: Element) =>
  (container.firstElementChild as HTMLElement).classList.contains("opacity-0");

/** True when a wordmark letter shows a variant other than its default one. */
function morphing(container: Element): boolean {
  return [...container.querySelectorAll("svg > g > g")].some((letter) => {
    const shown = [...letter.children].findIndex((v) => (v as SVGElement).style.opacity === "1");
    return shown > 0;
  });
}

// "Good to see you." types, then "What's next?", then morphs 10 s: one cycle is about 11.4 s.
void test("the greeting fades out after each cycle and types again, without end", async () => {
  const { container, unmount } = await mount(<ChatGreeting name={null} />);
  const root = container.firstElementChild as HTMLElement;
  // The fade lasts as long as the loop waits for it.
  assert.equal(root.style.transitionDuration, "700ms");
  assert.ok(!root.className.split(/\s+/).some((c) => /^(motion-safe:)?duration-/.test(c)));
  await wait(11_000);
  assert.equal(fading(container), false);
  await wait(1_000);
  assert.equal(fading(container), true);
  await wait(200);
  assert.equal(fading(container), false);
  await wait(11_000);
  assert.equal(fading(container), false);
  await wait(800);
  assert.equal(fading(container), true);
  await unmount();
});

void test("reduced motion that turns on mid-cycle stops the loop, and a running fade comes back", async () => {
  const { container, unmount } = await mount(<ChatGreeting name={null} />);
  await wait(5_000);
  await reduceMotion();
  await wait(30_000);
  assert.equal(fading(container), false);
  await unmount();

  reduced = false;
  const second = await mount(<ChatGreeting name={null} />);
  await wait(12_000);
  assert.equal(fading(second.container), true);
  await reduceMotion();
  assert.equal(fading(second.container), false);
  await wait(30_000);
  assert.equal(fading(second.container), false);
  await second.unmount();
});

void test("with reduced motion from the start the greeting never fades", async () => {
  reduced = true;
  const { container, unmount } = await mount(<ChatGreeting name={null} />);
  await wait(30_000);
  assert.equal(fading(container), false);
  assert.ok(container.textContent!.includes("Good to see you."));
  await unmount();
});

void test("an endless phrase keeps morphing past 10 seconds; a plain one settles", async () => {
  const endless = await mount(<MorphPhrase text="What's next?" height={30} endless />);
  const plain = await mount(<MorphPhrase text="What's next?" height={30} />);
  await wait(15_000);
  assert.equal(morphing(endless.container), true);
  assert.equal(morphing(plain.container), false);
  await reduceMotion();
  assert.equal(morphing(endless.container), false);
  await endless.unmount();
  await plain.unmount();
});
