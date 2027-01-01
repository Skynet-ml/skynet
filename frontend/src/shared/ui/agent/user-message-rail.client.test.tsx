/*
 * Mounts UserMessageRail in jsdom and checks which marks are current.
 * user-message-rail.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});

// jsdom has no IntersectionObserver; this one records its targets, and the test reports entries.
const observed = new Set<Element>();
let report: ((entries: Array<{ target: Element; isIntersecting: boolean }>) => void) | null = null;
class FakeIntersectionObserver {
  constructor(callback: (entries: Array<{ target: Element; isIntersecting: boolean }>) => void) {
    report = callback;
  }
  observe(el: Element) {
    observed.add(el);
  }
  unobserve(el: Element) {
    observed.delete(el);
  }
  disconnect() {
    observed.clear();
  }
}

Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  CustomEvent: dom.window.CustomEvent,
  localStorage: dom.window.localStorage,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IntersectionObserver: FakeIntersectionObserver,
  ResizeObserver: class {
    observe() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.HTMLElement.prototype.scrollTo = () => {};
dom.window.HTMLElement.prototype.setPointerCapture = () => {};
// jsdom does not lay out; the test names the mark under the pointer.
let under: Element | null = null;
dom.window.document.elementFromPoint = () => under;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { setKeyRules } = await import("@/shared/lib/key-rules");
const { createRoot } = await import("react-dom/client");
const { UserMessageRail, replyPreview } = await import("./user-message-rail");
const { AgentThread } = await import("./agent-thread");
const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");

after(() => dom.window.close());

const INDEXES = [0, 2, 4, 6];
const items = INDEXES.map((index) => ({
  index,
  label: `Turn ${index}`,
  text: `Turn ${index}\nsecond line`,
  reply: index === 6 ? "" : `Reply to ${index}`,
}));

const turn = (index: number) => {
  const el = document.createElement("div");
  el.dataset.userMessage = String(index);
  return el;
};

void test("the rail follows turns that mount again after an edit is cancelled", async () => {
  const box = document.createElement("div");
  const turns = new Map(INDEXES.map((index) => [index, turn(index)]));
  turns.forEach((el) => box.append(el));
  document.body.append(box);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<UserMessageRail items={items} scrollBox={box} />));
  const current = () =>
    [...container.querySelectorAll('[aria-current="true"]')].map((el) =>
      Number(el.getAttribute("data-rail-position")),
    );
  assert.deepEqual([...observed], [...turns.values()]);
  await React.act(async () => report!([{ target: turns.get(0)!, isIntersecting: true }]));
  assert.deepEqual(current(), [0]);

  // An edit of the first message unmounts the later turns; a cancel mounts new nodes.
  const old = [turns.get(4)!, turns.get(6)!];
  await React.act(async () => old.forEach((el) => el.remove()));
  const fresh = [turn(4), turn(6)];
  await React.act(async () => fresh.forEach((el) => box.append(el)));
  assert.ok(
    fresh.every((el) => observed.has(el)),
    "the new nodes are observed",
  );
  assert.ok(
    old.every((el) => !observed.has(el)),
    "the removed nodes are not",
  );

  // A late entry for a removed node does not count.
  await React.act(async () =>
    report!([
      { target: turns.get(0)!, isIntersecting: false },
      { target: old[0]!, isIntersecting: true },
      { target: fresh[1]!, isIntersecting: true },
    ]),
  );
  assert.deepEqual(current(), [3]);

  await React.act(async () => root.unmount());
  container.remove();
  box.remove();
});

async function mountRail() {
  const box = document.createElement("div");
  INDEXES.forEach((index) => box.append(turn(index)));
  document.body.append(box);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<UserMessageRail items={items} scrollBox={box} />));
  return {
    box,
    container,
    mark: (position: number) =>
      container.querySelector<HTMLElement>(`[data-rail-position="${position}"]`)!,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
      box.remove();
    },
  };
}

const pointer = (el: Element, type: string, buttons: number) =>
  React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent(type, { bubbles: true, button: 0, buttons }));
  });

void test("a press released outside the rail does not leave it scrubbing", async () => {
  const rail = await mountRail();
  let scrolls = 0;
  rail.box.scrollTo = () => void scrolls++;
  const list = rail.mark(0).parentElement!;

  under = rail.mark(0);
  await pointer(rail.mark(0), "pointerdown", 1);
  // The button comes up outside the rail, so the rail gets no pointerup.
  under = rail.mark(2);
  await pointer(rail.mark(2), "pointermove", 0);
  assert.equal(scrolls, 0, "a hover with no button does not jump the thread");
  assert.equal(list.hasAttribute("data-scrubbing"), false);

  // A held button still scrubs.
  under = rail.mark(0);
  await pointer(rail.mark(0), "pointerdown", 1);
  under = rail.mark(3);
  await pointer(rail.mark(3), "pointermove", 1);
  assert.equal(scrolls, 1, "a drag jumps to the turn under the pointer");
  await pointer(rail.mark(3), "pointerup", 0);
  under = null;
  await rail.unmount();
});

const rect = (el: Element, top: number) =>
  (el.getBoundingClientRect = () =>
    ({ top, left: 0, right: 800, bottom: top + 10, width: 800, height: 10 }) as DOMRect);

void test("a press shows the card with the message and its reply; leaving the rail hides it", async () => {
  const rail = await mountRail();
  const list = rail.mark(0).parentElement!;
  under = rail.mark(1);
  await pointer(rail.mark(1), "pointerdown", 1);
  const card = () => rail.container.querySelector('[role="tooltip"]');
  assert.match(card()?.textContent ?? "", /Turn 2\s+second line/);
  assert.match(card()?.textContent ?? "", /Reply to 2/);
  await pointer(rail.mark(1), "pointerup", 0);
  // React builds pointerleave from pointerout to a node outside the rail.
  await React.act(async () => {
    list.dispatchEvent(
      new dom.window.MouseEvent("pointerout", { bubbles: true, relatedTarget: document.body }),
    );
  });
  assert.equal(card(), null);

  // A message with no reply yet shows only its text.
  under = rail.mark(3);
  await pointer(rail.mark(3), "pointerdown", 1);
  assert.equal(card()?.querySelectorAll("p").length, 1);
  await pointer(rail.mark(3), "pointerup", 0);
  under = null;
  await rail.unmount();
});

void test("on a narrow screen the rail fills only the side of the text", async () => {
  const box = document.createElement("div");
  INDEXES.forEach((index) => box.append(turn(index)));
  document.body.append(box);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<UserMessageRail items={items} scrollBox={box} />));
  // The column's side is 0.75rem there, which is one mark (w-3) with no inset.
  const nav = container.querySelector("nav")!.className.split(" ");
  assert.ok(nav.includes("start-0"), nav.join(" "));
  const mark = container.querySelector('[data-rail-position="1"]')!.className.split(" ");
  assert.ok(mark.includes("w-3"), mark.join(" "));
  // Without it, touch screens widen every button to 44px, over the text.
  assert.ok(mark.includes("min-w-0!"), mark.join(" "));
  await React.act(async () => root.unmount());
  container.remove();
  box.remove();
});

void test("the card keeps the lines of a long message and ends it with an ellipsis", async () => {
  const text = Array.from({ length: 40 }, (_, i) => `Line ${i} ${"word ".repeat(30)}`).join("\n");
  const box = document.createElement("div");
  INDEXES.forEach((index) => box.append(turn(index)));
  document.body.append(box);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const long = items.map((item, i) => (i === 1 ? { ...item, text } : item));
  await React.act(async () => root.render(<UserMessageRail items={long} scrollBox={box} />));
  const mark = container.querySelector<HTMLElement>('[data-rail-position="1"]')!;
  under = mark;
  await pointer(mark, "pointerdown", 1);
  const message = container.querySelector('[role="tooltip"] p')!;
  assert.equal(message.textContent, text);
  assert.match(message.className, /whitespace-pre-wrap/);
  // The card takes no pointer, so text behind a scroll could not be reached.
  assert.match(message.className, /line-clamp-/);
  assert.doesNotMatch(message.className, /overflow-y-auto|truncate/);
  await pointer(mark, "pointerup", 0);
  under = null;
  await React.act(async () => root.unmount());
  container.remove();
  box.remove();
});

void test("a click jumps smoothly to a near turn and to a far one", async () => {
  const rail = await mountRail();
  const behaviors: string[] = [];
  rail.box.scrollTo = ((opts: ScrollToOptions) =>
    void behaviors.push(String(opts.behavior))) as never;
  Object.defineProperty(rail.box, "clientHeight", { configurable: true, value: 600 });
  rect(rail.box, 0);
  rect(rail.box.querySelector('[data-user-message="2"]')!, 300);
  rect(rail.box.querySelector('[data-user-message="6"]')!, 5000);
  await React.act(async () => rail.mark(1).click());
  await React.act(async () => rail.mark(3).click());
  assert.deepEqual(behaviors, ["smooth", "smooth"]);
  await rail.unmount();
});

void test("a new token does not pull the thread back to the bottom during a jump", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (token: number) =>
    React.act(async () =>
      root.render(
        <AgentThread
          scrollDeps={[token]}
          overlay={(box) => <UserMessageRail items={items} scrollBox={box} />}
        >
          {INDEXES.map((index) => (
            <div key={index} data-user-message={index} />
          ))}
        </AgentThread>,
      ),
    );
  await render(0);
  const box = container.querySelector<HTMLElement>(".overflow-y-auto.px-4")!;
  Object.defineProperty(box, "scrollHeight", { configurable: true, value: 5000 });
  Object.defineProperty(box, "clientHeight", { configurable: true, value: 600 });
  await render(1);
  assert.equal(box.scrollTop, 5000);
  await React.act(async () =>
    container.querySelector<HTMLElement>('[data-rail-position="0"]')!.click(),
  );
  // The first frame of the smooth scroll is still near the bottom.
  box.scrollTop = 4390;
  await React.act(async () => void box.dispatchEvent(new dom.window.Event("scroll")));
  await render(2);
  assert.equal(box.scrollTop, 4390);
  // Once the thread rests near the bottom, it follows the reply again.
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 200)));
  await render(3);
  assert.equal(box.scrollTop, 5000);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("Alt+Down and Alt+Up step through the turns, but not from a text field", async () => {
  const rail = await mountRail();
  const tops: number[] = [];
  rail.box.scrollTo = ((opts: ScrollToOptions) => void tops.push(opts.top ?? NaN)) as never;
  rect(rail.box, 0);
  INDEXES.forEach((index, i) =>
    rect(rail.box.querySelector(`[data-user-message="${index}"]`)!, -400 + i * 300),
  );
  const press = (key: string, target: EventTarget = document.body) =>
    React.act(async () => {
      target.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key, altKey: true, bubbles: true }),
      );
    });
  await press("ArrowDown");
  await press("ArrowUp");
  const field = document.createElement("textarea");
  document.body.append(field);
  await press("ArrowDown", field);
  field.remove();
  // The user's own keys replace the fixed ones, also in a field.
  setKeyRules([{ command: "thread.nextTurn", key: "alt+j" }]);
  await press("ArrowDown");
  await press("j");
  setKeyRules(null);
  // Turns sit at -400, -100, 200 and 500 against the thread top plus 16 px.
  assert.deepEqual(tops, [200 - 16, -100 - 16, 200 - 16]);
  await rail.unmount();
});

void test("a long reply is cut before the card clamps it", () => {
  assert.equal(replyPreview("  short  "), "short");
  assert.equal(replyPreview("x".repeat(1023)).length, 1023);
  assert.equal(replyPreview("x".repeat(1024)).length, 384);
});

/** Open a saved chat whose last user message lies 900 px below the top; returns the scroll place. */
async function openedAt(streaming: boolean) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (openKey: string | null, token: number) =>
    React.act(async () =>
      root.render(
        <AgentThread openKey={openKey} streaming={streaming} scrollDeps={[token]}>
          {openKey &&
            INDEXES.map((index) => (
              <div
                key={index}
                data-user-message={index}
                ref={(el) => void (el && rect(el, index === 6 ? 900 : 0))}
              />
            ))}
        </AgentThread>,
      ),
    );
  await render(null, 0);
  const box = container.querySelector<HTMLElement>(".overflow-y-auto.px-4")!;
  rect(box, 100);
  Object.defineProperty(box, "scrollHeight", { configurable: true, value: 5000 });
  Object.defineProperty(box, "clientHeight", { configurable: true, value: 600 });
  await render("chat-1", 1);
  const opened = box.scrollTop;
  box.scrollTop = 40;
  await React.act(async () => void box.dispatchEvent(new dom.window.Event("scroll")));
  await render("chat-1", 2);
  const later = box.scrollTop;
  await React.act(async () => root.unmount());
  container.remove();
  return { opened, later };
}

void test("a chat opens at the end, or at the last user message when Settings says so", async () => {
  assert.equal((await openedAt(false)).opened, 5000);
  setDevicePrefs({ openAtLastMessage: true });
  try {
    // The end, then 900 - 100 px to the message, less the 16 px of padding.
    assert.deepEqual(await openedAt(false), { opened: 5784, later: 40 });
    assert.equal((await openedAt(true)).opened, 5000);
  } finally {
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
  }
});
