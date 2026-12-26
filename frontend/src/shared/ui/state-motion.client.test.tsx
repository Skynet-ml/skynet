/*
 * Mounts the shared state motions (rolling number, count pulse, icon swap, drawn check) in jsdom.
 * state-motion.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});

let clock = 0;
let frames: Array<(now: number) => void> = [];
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  SVGElement: dom.window.SVGElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (step: (now: number) => void) => frames.push(step),
  cancelAnimationFrame: (id: number) => {
    frames[id - 1] = () => {};
  },
  // jsdom has no layout, so there is no size to watch.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
performance.now = () => clock;

const { createRoot } = await import("react-dom/client");
const { AnimatedNumber } = await import("./motion");
const { CountBadge } = await import("./count-badge");
const { DrawnCheck, IconSwap } = await import("./icon-swap");
const { Composer } = await import("./agent/composer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");

/** Move the clock and run the frames that wait. */
async function frameAt(ms: number) {
  clock = ms;
  const due = frames;
  frames = [];
  await React.act(async () => due.forEach((step) => step(ms)));
}

function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  return {
    container,
    render: (node: React.ReactNode) => React.act(async () => root.render(node)),
  };
}

after(() => dom.window.close());

void test("a number shows its first value at once and tells screen readers only the final one", async () => {
  const view = mount();
  await view.render(<AnimatedNumber value={40} />);
  const digits = () => view.container.querySelector("[aria-hidden]")?.textContent;
  const spoken = () => view.container.querySelector(".sr-only")?.textContent;
  assert.equal(digits(), "40");

  await view.render(<AnimatedNumber value={100} />);
  assert.equal(digits(), "40");
  assert.equal(spoken(), "100");
  await frameAt(clock + 600);
  assert.equal(digits(), "100");
});

void test("a change during a roll goes on from the figure on screen", async () => {
  const view = mount();
  await view.render(<AnimatedNumber value={0} />);
  const digits = () => Number(view.container.querySelector("[aria-hidden]")?.textContent);
  await view.render(<AnimatedNumber value={100} />);
  const start = clock;
  await frameAt(start + 300);
  const shown = digits();
  assert.equal(shown, 88);

  await view.render(<AnimatedNumber value={120} />);
  await frameAt(start + 316);
  assert.ok(digits() >= shown, `fell from ${shown} to ${digits()}`);
  await frameAt(start + 1000);
  assert.equal(digits(), 120);
});

void test("a count pulses on a new value, not on the first one or on an equal render", async () => {
  const view = mount();
  const pulses = () => view.container.querySelector(".count-pulse") !== null;
  await view.render(<CountBadge>{3}</CountBadge>);
  await view.render(<CountBadge>{3}</CountBadge>);
  assert.equal(pulses(), false);
  await view.render(<CountBadge>{2}</CountBadge>);
  assert.equal(pulses(), true);
});

void test("a swap keeps the old icon while the new one enters, and draws the check", async () => {
  const view = mount();
  const icons = () => view.container.querySelectorAll("svg, i").length;
  await view.render(
    <IconSwap id="copy">
      <i />
    </IconSwap>,
  );
  assert.equal(icons(), 1);
  await view.render(
    <IconSwap id="check">
      <DrawnCheck />
    </IconSwap>,
  );
  assert.equal(icons(), 2);
  const path = view.container.querySelector("path");
  assert.ok(path?.getAttribute("stroke-dasharray")?.startsWith("0"));
});

void test("a check that is there on the first render is whole", async () => {
  const view = mount();
  await view.render(
    <IconSwap id="check">
      <DrawnCheck />
    </IconSwap>,
  );
  const drawn = view.container.querySelector("path")?.getAttribute("stroke-dasharray");
  assert.ok(!drawn?.startsWith("0"), drawn ?? "");
});

void test("Send shows again when a turn that started with an empty draft ends at once", async () => {
  const view = mount();
  const draw = (value: string, streaming: boolean) =>
    view.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Composer
            value={value}
            onChange={() => {}}
            onSubmit={() => {}}
            onStop={() => {}}
            streaming={streaming}
          />
        </UserPrefsProvider>
      </LocaleProvider>,
    );
  const settle = async () => {
    for (let step = 0; step < 40; step += 1) await frameAt(clock + 16);
  };
  await draw("", false);
  await settle();
  await draw("", true);
  await frameAt(clock + 16);
  await frameAt(clock + 16);
  await draw("", false);
  await settle();
  await draw("again", false);
  await settle();
  const send = view.container.querySelector<HTMLElement>("button[type=submit]")?.parentElement;
  assert.equal(send?.style.opacity, "1");
});

void test("Stop shows again when the next turn starts at any frame of its exit", async () => {
  for (const draft of ["", "next"]) {
    for (let gap = 0; gap < 12; gap += 1) {
      const view = mount();
      const draw = (streaming: boolean) =>
        view.render(
          <LocaleProvider initialLocale="en">
            <UserPrefsProvider>
              <Composer
                value={draft}
                onChange={() => {}}
                onSubmit={() => {}}
                onStop={() => {}}
                streaming={streaming}
              />
            </UserPrefsProvider>
          </LocaleProvider>,
        );
      await draw(true);
      await frameAt(clock + 16);
      await draw(false);
      for (let step = 0; step < gap; step += 1) await frameAt(clock + 16);
      await draw(true);
      for (let step = 0; step < 40; step += 1) await frameAt(clock + 16);
      const stop = [...view.container.querySelectorAll("button[type=button]")].at(-1);
      const slot = stop?.parentElement as HTMLElement;
      const at = `draft "${draft}", ${gap} frames`;
      assert.equal(slot.style.opacity, "1", at);
      assert.notEqual(slot.style.pointerEvents, "none", at);
      assert.ok(["", "none"].includes(slot.style.transform), at);
    }
  }
});
