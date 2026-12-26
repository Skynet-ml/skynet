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
  // The CLI parts name the accounts through a feature that loads provider logos, which read these at import.
  customElements: dom.window.customElements,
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
const { TodoProgressPanel } = await import("./TodoProgressPanel");
const { listTurn, planState } = await import("../lib/todo-view");
const { CliTurnParts, hasCliTurnParts } = await import("./CliTurnParts");

after(() => dom.window.close());

const turn = (steps: TodoStep[], cutShort = false): AgentMessage => ({
  role: "assistant",
  content: "",
  todos: { explanation: "", steps, ...(cutShort ? { cutShort } : {}) },
});

type PanelExtras = Omit<React.ComponentProps<typeof TodoProgressPanel>, "messages" | "streaming">;

async function mount(messages: AgentMessage[], streaming: boolean, extras: PanelExtras = {}) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (m: AgentMessage[], s: boolean) =>
    React.act(async () =>
      root.render(<TodoProgressPanel messages={m} streaming={s} {...extras} />),
    );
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
  assert.equal(planState([list, wake], false), null);
  // Work in the background keeps it.
  assert.ok(planState([list, wake, { role: "assistant", content: "x" }], false, 1));
  assert.equal(planState([list, { role: "user", content: "hi" }], true)?.stale, true);
});

void test("a message never draws its own list: the panel is the one place", async () => {
  const lists = [turn(running), turn(running.map((s) => ({ ...s, status: "completed" as const })))];
  for (const message of lists) {
    assert.equal(hasCliTurnParts(message), false);
    // Its other parts stay.
    const container = document.createElement("div");
    const root = createRoot(container);
    await React.act(async () =>
      root.render(<CliTurnParts message={{ ...message, commentary: "Reading" }} />),
    );
    assert.equal(container.textContent, "Reading");
    await React.act(async () => root.unmount());
  }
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
  // The heading names the section, so a screen reader reads the intro once.
  assert.equal(p.getAttribute("aria-label"), null);
  assert.equal(p.getAttribute("aria-labelledby"), p.querySelector("h4")!.id);
  assert.ok(p.querySelector("h4")!.id);
  assert.equal(p.querySelector("button"), null);
  assert.equal(p.querySelector("[aria-expanded]"), null);
  assert.equal(p.querySelector('ul[role="list"]')?.children.length, 3);
  // The running step shows its running form; the status is for screen readers.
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

void test("a turn that is cut short with open steps keeps the plan, with no spinner", async () => {
  const view = await mount([turn(running)], true);
  await view.render([turn(running, true)], false);
  // The spinner fades out as the dots fade in.
  await settle();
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

void test("a plan with no intro has a name of its own", async () => {
  const view = await mount([turn(running)], true);
  const p = panel(view.container)!;
  assert.equal(p.querySelectorAll("h4").length, 0);
  assert.equal(p.getAttribute("aria-labelledby"), null);
  assert.ok(p.getAttribute("aria-label"));
  await view.unmount();
});

// [text of the model, text on screen, text of its code spans]
const asTyped: Array<[string, string, string[]]> = [
  ["Update __init__.py", "Update __init__.py", []],
  ["Add __init__.py and __main__.py", "Add __init__.py and __main__.py", []],
  ["Fix src/**/*.ts and lib/**/*.ts", "Fix src/**/*.ts and lib/**/*.ts", []],
  ["Use 2*3*4 = 24", "Use 2*3*4 = 24", []],
  ["Open C:\\_tmp\\*.log", "Open C:\\_tmp\\*.log", []],
  ["Read [docs](https://a.test) and ![x](https://a.test/x.png)", "Read [docs](https://a.test) and ![x](https://a.test/x.png)", []],
  ["Open <https://a.test> &amp; https://b.test", "Open <https://a.test> &amp; https://b.test", []],
  ["Drop <img src=x onerror=alert(1)> <script>x</script>", "Drop <img src=x onerror=alert(1)> <script>x</script>", []],
  ["1. Read\n# Title", "1. Read\n# Title", []],
  ["Run `npm test` in `src/__a__`", "Run npm test in src/__a__", ["npm test", "src/__a__"]],
  ["Keep ``a ` b`` whole", "Keep a ` b whole", ["a ` b"]],
  ["Keep `<b>` and `C:\\x`", "Keep <b> and C:\\x", ["<b>", "C:\\x"]],
  ["An open ` stays", "An open ` stays", []],
  ["Mixed ``a` stays", "Mixed ``a` stays", []],
];
for (const [typed, shown, code] of asTyped) {
  void test(`a step and an intro show as typed: ${JSON.stringify(typed)}`, async () => {
    const list = turn([{ step: typed, status: "pending" }]);
    const view = await mount([{ ...list, todos: { ...list.todos!, explanation: typed } }], true);
    const step = view.container.querySelector("li span[dir=auto]")!;
    for (const el of [step, view.container.querySelector("h4")!]) {
      assert.equal(el.textContent, shown);
      assert.deepEqual([...el.querySelectorAll("code")].map((c) => c.textContent), code);
      // A path keeps its order in a Hebrew step.
      assert.equal(el.querySelectorAll("code[dir=ltr]").length, code.length);
      assert.equal(el.querySelectorAll(":not(code)").length, 0, "only code spans are elements");
    }
    await view.unmount();
  });
}

void test("a turn that is cut short on its lone last step keeps the plan", () => {
  const last: TodoStep[] = [
    { step: "A", status: "completed" },
    { step: "B", status: "in_progress" },
  ];
  assert.deepEqual(planState([turn(last, true)], false)?.todos.steps, last);
});

void test("a turn that ends on its lone last step reads as done while its tasks run", async () => {
  const last: TodoStep[] = [
    { step: "A", status: "completed" },
    { step: "B", status: "in_progress", activeForm: "Doing B" },
  ];
  const view = await mount([turn(last)], false, { tasks: 1 });
  assert.deepEqual(
    rows(view.container).map((r) => r.textContent),
    ["DoneA", "DoneB"],
  );
  await view.unmount();
  // With another step open, the running one stopped.
  const open = await mount([turn(running)], false, { tasks: 1 });
  assert.equal(rows(open.container)[1]!.textContent, "StoppedRunning the suite");
  await open.unmount();
});

void test("while the turn waits, the running step holds with no spinner", async () => {
  const view = await mount([turn(running)], true, { waiting: true });
  const live = rows(view.container)[1]!;
  assert.equal(live.querySelectorAll("svg.animate-spin").length, 0);
  assert.ok(live.querySelector("[data-step-held]"));
  await view.unmount();
});

void test("the plan counts its running tasks, and the count opens them", async () => {
  let opened = 0;
  const view = await mount([turn(running)], true, { tasks: 2, onOpenTasks: () => opened++ });
  const button = panel(view.container)!.querySelector("button")!;
  assert.match(button.textContent ?? "", /2/);
  await React.act(async () => button.click());
  assert.equal(opened, 1);
  await view.unmount();
});

void test("the turn of the list is the messages from its user message to the next one", () => {
  const ask = (content: string, hidden = false): AgentMessage => ({ role: "user", content, hidden });
  const say = (content: string): AgentMessage => ({ role: "assistant", content });
  const list = turn(running);
  const [one, two, before, wake, late] = [ask("1"), ask("2"), say("a"), ask("w", true), say("b")];
  const cases: Array<[AgentMessage[], AgentMessage[]]> = [
    [[one, before], []],
    [[one, before, two, list], [two, list]],
    [[one, before, list, wake, late], [one, before, list, wake, late]],
    [[one, before, wake, list], [one, before, wake, list]],
    [[one, list, two, late], [one, list]],
    [[one, list, two, turn([])], []],
    [[list, late], [list, late]],
  ];
  for (const [messages, expected] of cases) assert.deepEqual(listTurn(messages), expected);
});
