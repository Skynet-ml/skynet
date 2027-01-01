/*
 * The find bar, the copy of chat text and the quote button, over a drawn chat.
 * chat-find.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

import { asWritten } from "./model-parts";
import type { AgentMessage, AgentToolCall } from "./types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  SVGElement: dom.window.SVGElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Range: dom.window.Range,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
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
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// jsdom has no layout: each box is in view, at the top of the page.
const rect = { top: 100, bottom: 120, left: 0, right: 50, width: 50, height: 20 };
dom.window.Element.prototype.getClientRects = () => [rect] as never;
dom.window.Range.prototype.getBoundingClientRect = () => rect as never;

const { setKeyRules } = await import("@/shared/lib/key-rules");
const { msg } = await import("@/shared/lib/messages");
const { createRoot } = await import("react-dom/client");
await import("./message-markdown");
const { ChatTranscript } = await import("./chat-transcript");
const { findRanges, holdsQuery, stepIndex } = await import("./chat-find");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");

const open = new Set<() => Promise<void>>();
afterEach(async () => {
  for (const unmount of open) await unmount();
});
after(() => dom.window.close());

const call = (id: string, payload: AgentToolCall["payload"]): AgentToolCall => ({
  id,
  tool: "Bash",
  reason: "",
  status: "done",
  startedAt: 0,
  endedAt: 1,
  payload,
});
const messages: AgentMessage[] = [
  { role: "user", content: "Where is the walrus?", ...asWritten("Where is the walrus?") },
  {
    role: "assistant",
    content: "The **walrus** sleeps.",
    toolCalls: [call("a", { command: "ls zebra" }), call("b", { command: "pwd" })],
  },
  { role: "user", content: "Thanks", ...asWritten("Thanks") },
  { role: "assistant", content: "Bye." },
];

const wait = (ms: number) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));

async function mount(props: Partial<React.ComponentProps<typeof ChatTranscript>> = {}) {
  const container = document.body.appendChild(document.createElement("div"));
  container.innerHTML = '<div style="overflow-y: auto"><div></div></div>';
  const chat = container.querySelector<HTMLElement>("div > div > div")!;
  const root = createRoot(chat);
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <ChatTranscript
          find
          messages={messages}
          streaming={false}
          editAndResend={() => true}
          isStepCall={() => true}
          renderToolCall={(c) => <span>{String(c.payload?.command)}</span>}
          {...props}
        />
      </LocaleProvider>,
    ),
  );
  const unmount = async () => {
    open.delete(unmount);
    await React.act(async () => root.unmount());
    container.remove();
  };
  open.add(unmount);
  await wait(20);
  return { container, chat };
}

const press = (target: EventTarget, key: string, more: KeyboardEventInit = {}) =>
  React.act(async () => {
    target.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...more }),
    );
  });
async function type(input: HTMLInputElement, text: string) {
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
      input,
      text,
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  // React draws at the end of each wait: the query, then the opened turn, then the opened group.
  for (let i = 0; i < 4; i++) await wait(160);
}

void test("a match goes over inline marks, but not from one block to the next", () => {
  const root = document.createElement("div");
  root.innerHTML =
    "<p>The <b>bold</b> word</p><p>next (a+b)</p><p>one<br>two</p><p class='sr-only'>bold</p>";
  document.body.append(root);
  const found = (query: string) => findRanges(root, query).map(String);
  assert.deepEqual(found("the bold  WORD"), ["The bold word"]);
  assert.deepEqual(found("bold"), ["bold"]);
  assert.deepEqual(found("wordnext"), []);
  assert.deepEqual(found("(a+b)"), ["(a+b)"]);
  assert.equal(found("one two").length, 1);
  assert.deepEqual(found("  "), []);
  root.remove();
});

void test("folded data holds a query by its values, with or without Markdown marks", () => {
  assert.equal(holdsQuery("bold word", "the **bold** word"), true);
  assert.equal(holdsQuery("zebra", { command: ["ls", { path: "/zebra" }] }), true);
  assert.equal(holdsQuery("command", { command: "ls" }), false);
  assert.equal(holdsQuery("z", "zebra"), false);
  assert.deepEqual([stepIndex(2, 1, 3), stepIndex(0, -1, 3), stepIndex(0, 1, 0)], [0, 2, -1]);
});

void test("the find bar counts, moves, opens folded work and folds it again", async () => {
  const { container, chat } = await mount();
  assert.equal(chat.textContent!.includes("ls zebra"), false);
  await press(window, "f", { ctrlKey: true, code: "KeyF" });
  const input = container.querySelector<HTMLInputElement>("[role=search] input")!;
  const status = () => container.querySelector("[role=search] [role=status]")!.textContent;
  assert.equal(document.activeElement, input);

  await type(input, "walrus");
  assert.match(status()!, /1\D+2/);
  await press(input, "Enter");
  assert.match(status()!, /2\D+2/);
  await press(input, "Enter");
  assert.match(status()!, /1\D+2/);
  await press(input, "Enter", { shiftKey: true });
  assert.match(status()!, /2\D+2/);

  await type(input, "zebra");
  assert.ok(chat.textContent!.includes("ls zebra"));
  assert.match(status()!, /1\D+1/);

  await press(input, "Escape");
  await wait(500);
  assert.equal(container.querySelector("[role=search]"), null);
  assert.equal(chat.textContent!.includes("ls zebra"), false);
});

void test("the find bar also stops at a drawn page that holds the text", async () => {
  const asked: string[] = [];
  const answers = new Map<string, (ids: string[]) => void>();
  const findEntries = (query: string) => {
    asked.push(query);
    return query === "wal" ? Promise.reject(new Error("off")) : new Promise<string[]>((done) => answers.set(query, done));
  };
  const { container, chat } = await mount({
    findEntries,
    isStepCall: () => false,
    renderToolCall: (c) => <div data-find-entry={c.id}>{"page"}</div>,
  });
  await press(window, "f", { ctrlKey: true, code: "KeyF" });
  const input = container.querySelector<HTMLInputElement>("[role=search] input")!;
  const status = () => container.querySelector("[role=search] [role=status]")!.textContent;
  const shown = () => [...chat.querySelectorAll<HTMLElement>("[data-find-current]")].map((box) => box.dataset.findEntry);
  const answer = (query: string, ids: string[]) => React.act(async () => answers.get(query)!(ids));

  await type(input, "w");
  await type(input, "wal");
  assert.deepEqual(asked, ["wal"], "one letter asks nothing");
  assert.match(status()!, /1\D+2/);

  await type(input, "chart");
  await type(input, "walrus");
  await answer("chart", ["a", "b"]);
  assert.match(status()!, /1\D+2/, "the answer for an older text is not used");
  await answer("walrus", ["b", "gone"]);
  assert.match(status()!, /1\D+3/);
  assert.deepEqual(shown(), []);
  const stops: Array<Array<string | undefined>> = [];
  for (let i = 0; i < 3; i++) {
    await press(input, "Enter");
    stops.push(shown());
  }
  assert.equal(stops.filter((stop) => stop[0] === "b").length, 1);
  assert.equal(stops.flat().length, 1, "the next place clears the mark");

  await type(input, "sales");
  assert.match(status()!, new RegExp(msg("shared.code_editor.find.no_results")));
  await answer("sales", ["a"]);
  assert.match(status()!, /1\D+1/);
  assert.deepEqual(shown(), ["a"]);
  await press(input, "Escape");
  assert.deepEqual(shown(), []);
});

void test("the keys stay with the browser when the chat has no find bar or is behind a dialog", async () => {
  const { container } = await mount();
  container.setAttribute("aria-hidden", "true");
  await press(window, "f", { ctrlKey: true, code: "KeyF" });
  assert.equal(container.querySelector("[role=search]"), null);
});

void test("the user's key for the find bar takes the place of Ctrl+F", async () => {
  const { container } = await mount();
  setKeyRules([{ command: "chat.find", key: "alt+g" }]);
  try {
    await press(window, "f", { ctrlKey: true, code: "KeyF" });
    assert.equal(container.querySelector("[role=search]"), null);
    await press(window, "g", { altKey: true, code: "KeyG" });
    assert.ok(container.querySelector("[role=search]"));
  } finally {
    setKeyRules(null);
  }
});

const select = async (from: Node, to: Node) => {
  await React.act(async () => {
    window.getSelection()!.setBaseAndExtent(from, 0, to, to.childNodes.length);
    document.dispatchEvent(new dom.window.Event("pointerup"));
  });
  await wait(10);
};
const quote = () =>
  [...document.querySelectorAll("button")].find((b) => b.closest(".fixed"));

void test("selected agent text goes to the next message as Markdown; user text does not", async () => {
  const cited: string[] = [];
  const { chat } = await mount({ onCite: (text) => cited.push(text) });
  const answer = chat.querySelector(".md-root:not(.md-user) p")!;
  await select(answer, answer);
  await React.act(async () => quote()!.click());
  assert.deepEqual(cited, ["The **walrus** sleeps."]);
  assert.equal(quote(), undefined);
  assert.equal(window.getSelection()!.isCollapsed, true);

  const own = chat.querySelector(".md-user p, .md-user")!;
  await select(own, own);
  assert.equal(quote(), undefined);
  await select(own, answer);
  assert.equal(quote(), undefined);
});

void test("selected agent text can go to a side chat instead of the next message", async () => {
  const cited: string[] = [];
  const aside: string[] = [];
  const { chat } = await mount({ onCite: (text) => cited.push(text), onAskSide: (text) => aside.push(text) });
  const answer = chat.querySelector(".md-root:not(.md-user) p")!;
  await select(answer, answer);
  const side = [...document.querySelectorAll("button")].find((b) =>
    b.textContent?.includes(msg("side_chats.command" as never)),
  );
  assert.ok(side, document.body.textContent ?? "");
  await React.act(async () => side.click());
  assert.deepEqual(aside, ["The **walrus** sleeps."]);
  assert.deepEqual(cited, []);
  assert.equal(window.getSelection()!.isCollapsed, true);
});

void test("a copy from the chat holds Markdown", async () => {
  const { chat } = await mount();
  const answer = chat.querySelector(".md-root:not(.md-user) p")!;
  window.getSelection()!.setBaseAndExtent(answer, 0, answer, answer.childNodes.length);
  const data = new Map<string, string>();
  const event = new dom.window.Event("copy", { bubbles: true, cancelable: true });
  Object.assign(event, {
    clipboardData: { setData: (kind: string, text: string) => data.set(kind, text) },
  });
  answer.dispatchEvent(event);
  assert.equal(data.get("text/plain"), "The **walrus** sleeps.");
  assert.equal(event.defaultPrevented, true);
});
