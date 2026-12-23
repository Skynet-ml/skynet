/*
 * Mounts the plan under the latest message in jsdom.
 * todo-progress-panel.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AgentMessage, TodoStep } from "@/shared/ui/agent/types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { TodoProgressPanel, planState, withoutDockedTodos } = await import("./TodoProgressPanel");
const { CliTurnParts, hasCliTurnParts } = await import("./CliTurnParts");

after(() => dom.window.close());

const turn = (steps: TodoStep[]): AgentMessage => ({
  role: "assistant",
  content: "",
  todos: { explanation: "", steps },
});

async function mount(messages: AgentMessage[], streaming: boolean) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (m: AgentMessage[], s: boolean) =>
    React.act(async () => root.render(<TodoProgressPanel messages={m} streaming={s} />));
  await render(messages, streaming);
  return { container, render, unmount: () => React.act(async () => root.unmount()) };
}

void test("the panel reads the latest list in the chat", () => {
  const old = turn([{ step: "Old", status: "pending" }]);
  const now = turn([{ step: "New", status: "pending" }]);
  const shown = (messages: AgentMessage[]) => planState(messages, true)?.todos.steps[0]?.step;
  assert.equal(shown([old, { role: "user", content: "hi" }, now]), "New");
  assert.equal(shown([old, { role: "assistant", content: "x" }]), "Old");
  assert.equal(shown([{ role: "user", content: "hi" }]), undefined);
});

void test("a cleared list hides the plan, and an older list does not come back", () => {
  const old = turn([{ step: "Old", status: "pending" }]);
  assert.equal(planState([old, { role: "user", content: "hi" }, turn([])], true), null);
  assert.equal(planState([old, turn([])], false), null);
});

void test("a hidden row that the app wrote does not make the plan old", () => {
  const list = turn([{ step: "Open", status: "in_progress" }, { step: "Next", status: "pending" }]);
  const wake: AgentMessage = { role: "user", content: "wake", hidden: true };
  assert.equal(planState([list, wake], true)?.stale, false);
  assert.ok(planState([list, wake, { role: "assistant", content: "x" }], false));
  assert.equal(planState([list, { role: "user", content: "hi" }], true)?.stale, true);
});

void test("a list shows once: docked, or as the card of the message that owns it", async () => {
  const open: TodoStep[] = [{ step: "Open", status: "in_progress" }, { step: "Next", status: "pending" }];
  const done: TodoStep[] = [{ step: "Open", status: "completed" }];
  const cards = async (messages: AgentMessage[], streaming: boolean) => {
    const docked = planState(messages, streaming)?.todos;
    const container = document.createElement("div");
    const root = createRoot(container);
    await React.act(async () =>
      root.render(
        <>
          {messages.map((m, i) => (
            <div key={i}>
              <CliTurnParts message={withoutDockedTodos(m, docked)} />
            </div>
          ))}
        </>,
      ),
    );
    const shown = [...container.children].map((c) => c.querySelector("section") !== null);
    await React.act(async () => root.unmount());
    return shown;
  };
  // Live, and stopped with open steps: only the older list keeps its card.
  assert.deepEqual(await cards([turn(open), user, turn(open)], true), [true, false, false]);
  assert.deepEqual(await cards([turn(open), user, turn(open)], false), [true, false, false]);
  // A list from before the user's latest message is docked with a note.
  assert.deepEqual(await cards([turn(open), user], true), [false, false]);
  // The panel is hidden, so the card is the record.
  assert.deepEqual(await cards([turn(done)], false), [true]);
  assert.deepEqual(await cards([turn(open), user], false), [true, false]);
  // The message keeps its other parts, and a message with only the list adds no wrapper.
  const noted: AgentMessage = { ...turn(open), commentary: "Reading" };
  assert.equal(withoutDockedTodos(noted, noted.todos).commentary, "Reading");
  const only = turn(open);
  assert.equal(hasCliTurnParts(withoutDockedTodos(only, only.todos)), false);
});

const panel = (c: HTMLElement) => c.querySelector<HTMLElement>("[data-testid=todo-progress]");
const rows = (c: HTMLElement) => [...c.querySelectorAll<HTMLElement>("li[data-status]")];
const user: AgentMessage = { role: "user", content: "next" };
// The exit fold runs on motion's clock; wait it out before a hidden check.
const settle = () => React.act(() => new Promise((r) => setTimeout(r, 400)));

const running: TodoStep[] = [
  { step: "Read the code", status: "completed" },
  { step: "Run the suite", status: "in_progress", activeForm: "Running the suite" },
  { step: "Write the fix", status: "pending" },
];

void test("while the agent works, the plan shows the intro and every step, with no toggle", async () => {
  const msgs: AgentMessage[] = [
    { role: "assistant", content: "", todos: { explanation: "Fix the bug", steps: running } },
  ];
  const view = await mount(msgs, true);
  const p = panel(view.container)!;
  assert.ok(p);
  assert.equal(p.querySelector("h4")?.textContent, "Fix the bug");
  assert.equal(p.getAttribute("aria-label"), "Fix the bug");
  assert.equal(p.querySelector("button"), null);
  assert.equal(p.querySelector("[aria-expanded]"), null);
  assert.equal(p.querySelector('ul[role="list"]')?.children.length, 3);
  // The running step shows its running form, as the transcript's card does; the status is for screen readers.
  assert.deepEqual(
    rows(view.container).map((r) => r.textContent),
    ["DoneRead the code", "In progressRunning the suite", "PendingWrite the fix"],
  );
  const [done, live, next] = rows(view.container);
  assert.ok(live!.querySelector("svg.animate-spin"));
  assert.ok(live!.className.includes("text-foreground"));
  assert.ok(done!.className.includes("text-muted-foreground"));
  assert.ok(next!.className.includes("text-muted-foreground"));
  await view.unmount();
});

void test("with no running step, the first open step reads as current", async () => {
  const steps: TodoStep[] = [
    { step: "A", status: "completed" },
    { step: "B", status: "pending" },
    { step: "C", status: "pending" },
  ];
  const view = await mount([turn(steps)], true);
  const [, b, c] = rows(view.container);
  assert.ok(b!.className.includes("text-foreground"));
  assert.ok(c!.className.includes("text-muted-foreground"));
  await view.unmount();
});

void test("the plan goes when the turn ends with every step done", async () => {
  const view = await mount([turn(running)], true);
  assert.ok(panel(view.container));
  await view.render([turn(running.map((s) => ({ ...s, status: "completed" as const })))], false);
  await settle();
  assert.equal(panel(view.container), null);
  await view.unmount();
});

void test("a turn that stops with open steps keeps the plan, with no spinner", async () => {
  const view = await mount([turn(running)], true);
  await view.render([turn(running)], false);
  assert.ok(panel(view.container));
  const live = rows(view.container)[1]!;
  assert.equal(live.querySelector("svg.animate-spin"), null);
  assert.ok(live.querySelector("[data-step-held]"));
  assert.equal(live.textContent, "StoppedRunning the suite");
  await view.unmount();
});

void test("a new message keeps an unfinished plan with a note, and drops a finished one", async () => {
  const open = await mount([turn(running), user], true);
  assert.match(panel(open.container)!.textContent ?? "", /from before your last message/);
  assert.equal(open.container.querySelector("svg.animate-spin"), null);
  // The agent works on the new message, not on this step.
  assert.equal(rows(open.container)[1]!.textContent, "StoppedRunning the suite");
  await open.render([turn(running), user], false);
  await settle();
  assert.equal(panel(open.container), null);
  await open.unmount();

  const finished = await mount([turn([{ step: "A", status: "completed" }]), user], true);
  assert.equal(panel(finished.container), null);
  await finished.unmount();
});

void test("a turn that ends with only the last step running counts as finished", async () => {
  const last: TodoStep[] = [
    { step: "A", status: "completed" },
    { step: "B", status: "in_progress" },
  ];
  const view = await mount([turn(last)], true);
  assert.ok(panel(view.container));
  await view.render([turn(last)], false);
  await settle();
  assert.equal(panel(view.container), null);
  await view.unmount();
});

void test("a chat that opens idle with a finished plan shows nothing", async () => {
  const view = await mount([turn([{ step: "A", status: "completed" }])], false);
  assert.equal(panel(view.container), null);
  await view.unmount();
});

void test("a long plan shows 12 steps around the current one, with notes for the rest", async () => {
  const steps: TodoStep[] = [
    ...Array.from({ length: 6 }, (_, i): TodoStep => ({ step: `Done ${i}`, status: "completed" })),
    { step: "Now", status: "in_progress" },
    ...Array.from({ length: 13 }, (_, i): TodoStep => ({ step: `Next ${i}`, status: "pending" })),
  ];
  const view = await mount([turn(steps)], true);
  const list = rows(view.container);
  assert.equal(list.length, 12);
  assert.match(list[0]!.textContent ?? "", /^DoneDone 5/);
  assert.match(list[1]!.textContent ?? "", /^In progressNow/);
  const text = panel(view.container)!.textContent ?? "";
  assert.match(text, /5 earlier steps/);
  assert.match(text, /3 more steps to go/);
  // The notes are text, not controls.
  assert.equal(panel(view.container)!.querySelector("button"), null);
  await view.unmount();
});

void test("the panel hides when the chat has no list", async () => {
  const empty = await mount([{ role: "user", content: "hi" }], true);
  assert.equal(panel(empty.container), null);
  await empty.unmount();
});
