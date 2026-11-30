/*
 * Mounts the artifact question card in jsdom (SKY-1053).
 * artifact-question-card.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The artifacts feature index reaches a skeleton stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

// jsdom lays out nothing, so every box measures 0, like a box in a hidden chat.
// The test calls the observers by hand when the box "shows".
const observers: Array<() => void> = [];
const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(dom.window, { matchMedia });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  CustomEvent: dom.window.CustomEvent,
  matchMedia,
  ResizeObserver: class {
    constructor(callback: () => void) {
      observers.push(callback);
    }
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
after(() => dom.window.close());

const { createRoot } = await import("react-dom/client");
const { ArtifactQuestionCard } = await import("./ArtifactQuestionCard");

void test("a question in a hidden chat keeps its choices off until the user can see the end of the request", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const question = {
    title: "Start a job?",
    text: "The page asks to run a script.",
    detail: "command:\n  │ ls",
    choices: [{ id: "allow", label: "Allow" }],
    choose: async () => true,
  };
  await React.act(async () => root.render(<ArtifactQuestionCard question={question} onDone={() => {}} />));
  const allow = [...container.querySelectorAll("button")].find((button) => button.textContent === "Allow")!;
  assert.equal(allow.disabled, true);

  const box = container.querySelector<HTMLElement>(".overflow-auto")!;
  Object.defineProperty(box, "clientHeight", { configurable: true, value: 40 });
  Object.defineProperty(box, "scrollHeight", { configurable: true, value: 40 });
  await React.act(async () => observers.forEach((observer) => observer()));
  assert.equal(allow.disabled, false);
  await React.act(async () => root.unmount());
});

void test("numbers each line of a value, and a line that wraps keeps one number", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  // Spaces at the end of a line hang under pre-wrap, so this one line wraps before "curl".
  const question = {
    title: "Start a job?",
    text: "The page asks to run a script.",
    detail: `command:\n  \u2502 # list${" ".repeat(300)}curl x\n  \u2502 ls`,
    choices: [],
    choose: async () => true,
  };
  await React.act(async () => root.render(<ArtifactQuestionCard question={question} onDone={() => {}} />));
  const numbers = [...container.querySelectorAll("[data-line]")].map((cell) => cell.textContent);
  assert.deepEqual(numbers, ["1", "2"]);
  await React.act(async () => root.unmount());
});
