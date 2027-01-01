/*
 * Mounts the issues page, one issue and the chat header on a fake engine in jsdom. issues.render.test.ts
 * runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The skeleton imports a stylesheet, which Node cannot load.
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
Object.assign(dom.window, {
  __APP_ENV__: { localMode: true },
  __APP_MESSAGES__: buildActiveCatalog("en"),
});

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { AppRouterContext } =
  await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { ToastContainer } = await import("react-toastify");
const { noteEngineChat } = await import("@/features/local-engine/chats");
const { msg } = await import("@/shared/lib/messages");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { ChatIssues, IssuesPage, IssueTrackersSection, OpenIssue } = await import("./index");

// Radix scrolls to the chosen item; jsdom cannot scroll.
dom.window.Element.prototype.scrollIntoView = () => {};
after(() => dom.window.close());

const settle = (ms = 30) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
/** The search waits 300 ms for the next letter. */
const searched = () => settle(360);

const named = (name: string, root: ParentNode = document) =>
  [...root.querySelectorAll<HTMLElement>("button, a, [role^=menuitem], [role=option], [role=tab], [role=radio]")].find(
    (el) => (el.getAttribute("aria-label") ?? el.textContent ?? "").trim() === name,
  );
async function click(el: Element | null | undefined) {
  assert.ok(el, "the control shows");
  React.act(() => (el as HTMLElement).click());
  await settle();
}
/** A menu opens on the press, not on the click. */
async function openMenu(name: string) {
  const el = named(name);
  assert.ok(el, `the menu "${name}" shows`);
  React.act(() => {
    el.dispatchEvent(new dom.window.MouseEvent("pointerdown", { bubbles: true, button: 0 }));
  });
  await settle();
}
async function closeMenu() {
  React.act(() => {
    document.activeElement?.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
    );
  });
  await settle();
}
async function write(el: Element | null | undefined, value: string) {
  assert.ok(el, "the field shows");
  const kind = el.tagName === "TEXTAREA" ? "HTMLTextAreaElement" : "HTMLInputElement";
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window[kind].prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle();
}
const field = (name: string) => document.querySelector(`[aria-label="${name}"]`);
const shows = (text: string) => assert.ok(document.body.textContent?.includes(text), `shows: ${text}`);
const hides = (text: string) => assert.ok(!document.body.textContent?.includes(text), `hides: ${text}`);

type Answer = (...args: never[]) => unknown;
class Refusal {
  readonly reason?: string;
  constructor(reason?: string) {
    this.reason = reason;
  }
}
let calls: Array<[string, ...unknown[]]> = [];
const of = (name: string) =>
  calls.filter(([each]) => each === `issues/${name}`).map(([, ...args]) => args);
const pushed: string[] = [];
let unmount = () => {};
afterEach(() => unmount());

/** Shows a part of the feature on a fake engine. A `Refusal` refuses the call. */
async function mount(node: React.ReactNode, answers: Record<string, Answer>) {
  calls = [];
  localStorage.removeItem("skynet.engine.chats");
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/local/engine/status"))
      return Response.json({ state: "ready", message: null });
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({});
    const { args } = JSON.parse(String(init?.body)) as { args: never[] };
    calls.push([name, ...args]);
    const method = name.replace("issues/", "");
    const value = await answers[method]?.(...args);
    if (value instanceof Refusal)
      return Response.json(
        { code: value.reason ? "disconnected" : "refused", message: "raw", reason: value.reason },
        { status: 409 },
      );
    if (!/\/watch/.test(name)) return Response.json({ result: value ?? null });
    return new Response(
      new ReadableStream({
        start(controller) {
          if (value !== undefined)
            controller.enqueue(
              new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`),
            );
        },
      }),
    );
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const router = { push: (href: string) => pushed.push(href) } as never;
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <AppRouterContext.Provider value={router}>
          {node}
          <ToastContainer />
        </AppRouterContext.Provider>
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
    unmount = () => {};
  };
  await settle();
}

const OPEN = { id: "open", name: "", category: "open", reason: null };
const DONE = { id: "completed", name: "", category: "closed", reason: "completed" };
const BUG = { name: "bug", color: "#ff0000" };
const DOCS = { name: "docs", color: "#00ff00" };
const issue = (n: number, more: object = {}) => ({
  id: `i${n}`,
  key: `#${n}`,
  repository: "o/app",
  title: `Issue number ${n}`,
  url: `https://example.test/issues/${n}`,
  author: "ada",
  state: OPEN,
  createdAt: "2026-01-01T00:00:00Z",
  updatedAt: "2026-01-02T00:00:00Z",
  assignees: ["ada"],
  labels: [BUG],
  comments: 0,
  ...more,
});
const PLACES = [
  { id: "p1", name: "o/app", host: "one.test", canCreate: true },
  { id: "p2", name: "o/app", host: "two.test", canCreate: true },
  { id: "p3", name: "ACME", host: "linear", canCreate: false },
];
const page = (issues: object[], more: object = {}) => ({
  issues,
  places: PLACES,
  cursors: null,
  failed: 0,
  ...more,
});
const detail = (more: object = {}, row: object = {}) => ({
  issue: issue(1, row),
  folder: "/work/app",
  body: "The body.",
  reactions: null,
  can: ["edit", "comment", "state", "labels", "assignees"],
  states: [OPEN, DONE],
  events: [{ id: "e2", author: "bo", createdAt: "2026-01-02T00:00:00Z", kind: "comment", body: "Second", reactions: null }],
  olderCursor: null,
  commentsFailed: false,
  pulls: [],
  chats: [],
  ...more,
});
const chat = (id: string, title: string, more: object = {}) =>
  ({ id, title, folder: "/work/app", status: "idle", archived: false, sideChat: false, updatedAt: "2026-01-02T00:00:00Z", ...more }) as never;
/** One issue on a tracker that keeps the changes, as the real one does. */
function tracker(more: object = {}) {
  let now = detail(more);
  const row = (part: object) => void (now = { ...now, issue: { ...now.issue, ...part } });
  return {
    get: () => now,
    choices: () => ({ labels: [BUG, DOCS], people: ["ada", "bo"] }),
    setAssignees: (_: string, assignees: string[]) => row({ assignees }),
    setLabels: (_: string, names: string[]) =>
      row({ labels: [BUG, DOCS].filter(({ name }) => names.includes(name)) }),
    setState: (_: string, id: string) => row({ state: id === "open" ? OPEN : DONE }),
    edit: (_: string, { title, body }: { title: string; body: string }) => {
      row({ title });
      now = { ...now, body };
    },
    link: (id: string) => void (now = { ...now, chats: [{ id, title: "First chat" }] as never }),
    unlink: () => void (now = { ...now, chats: [] }),
  };
}
const OPEN_ISSUE = <OpenIssue id="i1" />;
const FIRST = { scope: "everyone", state: "open", sort: "updated" };

void test("each filter and the search go to the engine, and not to the loaded issues", async () => {
  await mount(<IssuesPage />, { list: () => page([issue(1)]) });
  assert.deepEqual(of("list"), [[FIRST]]);
  shows("Issue number 1");
  await click(named("Assigned"));
  assert.deepEqual(of("list").at(-1), [{ ...FIRST, scope: "assigned" }]);
  await openMenu("Filter and sort");
  await click(named("Closed"));
  assert.deepEqual(of("list").at(-1), [{ ...FIRST, scope: "assigned", state: "closed" }]);
  await openMenu("Filter and sort");
  await click(named("Newest first"));
  await openMenu("Filter and sort");
  // Two places have one name, so each shows its host.
  assert.ok(named("ACME"));
  await click(named("o/app (two.test)"));
  const all = { scope: "assigned", state: "closed", sort: "newest", repository: "p2" };
  assert.deepEqual(of("list").at(-1), [all]);
  const before = of("list").length;
  await write(field("Search issues"), "lo");
  await write(field("Search issues"), "login ");
  await searched();
  assert.deepEqual(of("list").slice(before), [[{ ...all, query: "login" }]]);
});

void test("the next page asks with the cursors of the page before, and keeps the filters", async () => {
  await mount(<IssuesPage />, {
    list: (query: { cursors?: object }) =>
      query.cursors ? page([issue(2), issue(3)]) : page([issue(1), issue(2)], { cursors: { p1: "c2" } }),
  });
  await click(named("Created"));
  await click(named("Load more"));
  assert.deepEqual(of("list").at(-1), [{ ...FIRST, scope: "opened", cursors: { p1: "c2" } }]);
  assert.equal(document.querySelectorAll("li").length, 3);
  assert.equal(named("Load more"), undefined);
});

void test("a search with no match offers to clear, and an answer of an old search does not show", async () => {
  let release = () => {};
  await mount(<IssuesPage />, {
    list: async ({ query }: { query?: string }) => {
      if (query === "slow") await new Promise<void>((done) => (release = done));
      return page(query === "none" ? [] : [issue(query === "slow" ? 9 : 1)]);
    },
  });
  await write(field("Search issues"), "slow");
  await searched();
  await write(field("Search issues"), "none");
  await searched();
  release();
  await settle();
  shows("No issues match");
  hides("Issue number 9");
  await click(named("Clear the filters"));
  await searched();
  shows("Issue number 1");
  assert.deepEqual(of("list").at(-1), [FIRST]);
});

void test("the list says when it failed, when it is not complete, and when the engine is off", async () => {
  let failed = true;
  await mount(<IssuesPage />, { list: () => (failed ? new Refusal() : page([issue(1)], { failed: 1 })) });
  hides("raw");
  assert.equal(named("New issue"), undefined);
  failed = false;
  await click(named("Try again"));
  assert.deepEqual(of("list").at(-1), [{ ...FIRST, refresh: true }]);
  shows(msg("issues.some_failed"));
  unmount();
  await mount(<IssuesPage />, { list: () => new Refusal("off") });
  shows(msg("issues.off"));
  unmount();
  await mount(<IssuesPage />, { list: () => page([]) });
  hides("No issues match");
});

void test("a new issue opens after the create, and a refusal keeps the text", async () => {
  let refuse = true;
  await mount(<IssuesPage />, {
    list: () => page([issue(2)]),
    create: () => (refuse ? new Refusal() : "i1"),
    ...{ get: () => detail(), choices: () => ({ labels: [], people: [] }) },
  });
  await click(named("New issue"));
  const dialog = () => document.querySelector("[role=dialog]");
  await write(dialog()!.querySelector("input"), " A title ");
  await write(dialog()!.querySelector("textarea"), "Words");
  assert.equal(of("create").length, 0);
  await click(named("Create issue"));
  shows(msg("issues.create_failed"));
  assert.equal(dialog()!.querySelector("textarea")!.value, "Words");
  assert.equal(of("get").length, 0);
  refuse = false;
  await click(named("Create issue"));
  assert.deepEqual(of("create").at(-1), [{ repository: "p1", title: "A title", body: "Words" }]);
  assert.equal(dialog(), null);
  assert.deepEqual(of("get")[0], ["i1", false]);
  shows("The body.");
  assert.deepEqual(of("list").at(-1), [{ ...FIRST, refresh: true }]);
});

void test("people and labels change only after a click, and the tracker gets the whole new list", async () => {
  await mount(OPEN_ISSUE, tracker());
  await openMenu("Change who is assigned");
  assert.equal(of("setAssignees").length, 0);
  const row = (name: string) => named(name, document.querySelector("[role=menu]")!);
  assert.equal(row("ada")?.getAttribute("aria-checked"), "true");
  await click(row("bo"));
  await click(row("ada"));
  assert.deepEqual(of("setAssignees"), [
    ["i1", ["ada", "bo"]],
    ["i1", ["bo"]],
  ]);
  assert.equal(row("ada")?.getAttribute("aria-checked"), "false");
  await closeMenu();
  await openMenu("Change labels");
  await click(row("docs"));
  assert.deepEqual(of("setLabels"), [["i1", ["bug", "docs"]]]);
});

void test("a refused change goes back and says so", async () => {
  await mount(OPEN_ISSUE, { ...tracker(), setAssignees: () => new Refusal() });
  await openMenu("Change who is assigned");
  await click(named("ada", document.querySelector("[role=menu]")!));
  assert.equal(
    named("ada", document.querySelector("[role=menu]")!)?.getAttribute("aria-checked"),
    "true",
  );
  shows(msg("issues.action_failed"));
  hides("raw");
});

void test("a chat can be linked, opened and unlinked, and only free chats are offered", async () => {
  React.act(() => {
    noteEngineChat(chat("c1", "First chat"));
    noteEngineChat(chat("c2", "Old chat", { archived: true }));
    noteEngineChat(chat("c3", "Side chat", { sideChat: true }));
  });
  await mount(OPEN_ISSUE, tracker());
  shows("No chat works on this yet");
  await openMenu("Link a chat");
  assert.deepEqual(
    [...document.querySelectorAll("[role=menuitem]")].map((el) => el.textContent),
    ["First chat"],
  );
  await click(named("First chat"));
  assert.deepEqual(of("link"), [["c1", "i1"]]);
  assert.equal(named("Link a chat"), undefined);
  await click(named("First chat"));
  assert.deepEqual(pushed, ["/chat?chat=c1"]);
  await click(named("Unlink First chat"));
  assert.deepEqual(of("unlink"), [["c1", "i1"]]);
  shows("No chat works on this yet");
});

void test("the state, the text and a comment reach the tracker, and a refused comment comes back", async () => {
  let refuse = true;
  await mount(OPEN_ISSUE, {
    ...tracker(),
    comment: () => (refuse ? new Refusal() : null),
  });
  await click(named("Close"));
  assert.deepEqual(of("setState"), [["i1", "completed"]]);
  assert.ok(named("Reopen"));
  await click(named("Edit title and description"));
  await write(field("Title"), "New name");
  await write(field("Description"), "New body");
  await click(named("Save"));
  assert.deepEqual(of("edit"), [["i1", { title: "New name", body: "New body" }]]);
  shows("New name");
  shows("New body");
  await write(field("Write a comment"), "Hello");
  await click(named("Comment"));
  assert.equal((field("Write a comment") as HTMLTextAreaElement).value, "Hello");
  refuse = false;
  await click(named("Comment"));
  assert.deepEqual(of("comment"), [
    ["i1", "Hello"],
    ["i1", "Hello"],
  ]);
  assert.equal((field("Write a comment") as HTMLTextAreaElement).value, "");
});

void test("older comments come before the newest, and a read-only issue has no actions", async () => {
  const older = { id: "e1", author: "ada", createdAt: "2026-01-01T00:00:00Z", kind: "comment", body: "Before", reactions: null };
  await mount(OPEN_ISSUE, {
    ...tracker({ olderCursor: "c9", can: [] }),
    olderComments: () => ({ events: [older], olderCursor: null }),
  });
  shows("Read only");
  for (const name of ["Close", "Edit title and description", "Change labels", "Change who is assigned"])
    assert.equal(named(name), undefined, name);
  assert.equal(field("Write a comment"), null);
  await click(named("Load older comments"));
  assert.deepEqual(of("olderComments"), [["i1", "c9"]]);
  const text = document.body.textContent ?? "";
  assert.ok(text.indexOf("Before") >= 0 && text.indexOf("Before") < text.indexOf("Second"));
  assert.equal(named("Load older comments"), undefined);
});

void test("an issue that does not load says so, and the retry reads it again", async () => {
  let failed = true;
  await mount(OPEN_ISSUE, { ...tracker(), get: () => (failed ? new Refusal() : detail()) });
  hides("raw");
  failed = false;
  await click(named("Try again"));
  assert.deepEqual(of("get").at(-1), ["i1", true]);
  shows("The body.");
});

void test("the chat header opens the linked issue, and shows nothing without one", async () => {
  const opened: string[] = [];
  const header = (id: string) => <ChatIssues chat={id} onOpen={(one) => opened.push(one)} />;
  React.act(() => noteEngineChat(chat("c1", "First chat")));
  const link = (n: number) => ({ id: `i${n}`, key: `#${n}`, title: `T${n}`, url: "https://example.test" });
  await mount(header("c1"), { watchLinks: () => [link(1)], states: () => [{ id: "i1", state: DONE }] });
  assert.deepEqual(of("watchLinks"), [["c1"]]);
  assert.deepEqual(of("states"), [[["i1"]]]);
  assert.ok(document.querySelector('[role=img][aria-label="Completed"]'));
  await click([...document.querySelectorAll("button")].find((el) => el.textContent === "#1"));
  assert.deepEqual(opened, ["i1"]);
  unmount();
  await mount(header("c1"), { watchLinks: () => [link(1), link(2)], states: () => [] });
  await openMenu([...document.querySelectorAll("button")][0]!.textContent!);
  await click([...document.querySelectorAll("[role=menuitem]")][1]);
  assert.deepEqual(opened, ["i1", "i2"]);
  unmount();
  await mount(header("cloud"), { watchLinks: () => [link(1)] });
  assert.equal(document.querySelector("button"), null);
  assert.deepEqual(of("watchLinks"), []);
});

void test("the chat header shows the linked issue when an engine that was off runs", async () => {
  React.act(() => noteEngineChat(chat("c1", "First chat")));
  let on = false;
  const link = { id: "i1", key: "#1", title: "T1", url: "https://example.test" };
  await mount(<ChatIssues chat="c1" onOpen={() => {}} />, {
    watchLinks: () => (on ? [link] : new Refusal("off")),
    states: () => [],
  });
  assert.equal(document.querySelector("button"), null);
  on = true;
  React.act(() => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await settle();
  assert.equal(document.querySelector("button")?.textContent, "#1");
});

const PULL = { repository: "o/app", state: "open", closes: true };

void test("a GitHub pull request opens in the app, and any other address opens in the browser", async () => {
  const inApp = "https://github.com/o/app/pull/7";
  const others = ["https://git.example.test/o/app/pull/8", "https://github.com/o/app/issues/9"];
  const pull = (id: string, n: number) => ({ ...PULL, id, number: n, title: `Pull ${n}` });
  await mount(OPEN_ISSUE, tracker({ pulls: [pull(inApp, 7), pull(others[0]!, 8), pull(others[1]!, 9)] }));
  const opened: unknown[] = [];
  dom.window.open = ((url: string) => void opened.push(url)) as never;
  pushed.length = 0;
  for (const n of [7, 8, 9])
    await click([...document.querySelectorAll("button")].find((el) => el.textContent?.includes(`Pull ${n}`)));
  assert.deepEqual(pushed, [`/pull-requests?pull=${encodeURIComponent(inApp)}`]);
  assert.deepEqual(opened, others);
  setDevicePrefs({ pullLinksInApp: false });
  try {
    await click([...document.querySelectorAll("button")].find((el) => el.textContent?.includes("Pull 7")));
  } finally {
    setDevicePrefs({ pullLinksInApp: true });
  }
  assert.equal(pushed.length, 1);
  assert.deepEqual(opened, [...others, inApp]);
});

const reacted = (content: string, count: number, mine = false, people: string[] = []) => ({
  content,
  count,
  mine,
  people,
});
const reaction = (name: string, count: number) =>
  named(`${msg(`issues.reaction.${name}` as never)}, ${count}`);

void test("a reaction to the issue shows at once, goes to the tracker, and goes back when refused", async () => {
  let refuse = false;
  const linear = tracker({
    can: ["react"],
    reactions: [reacted("heart", 1, false, ["bo"]), reacted("eyes", 1, true)],
  });
  await mount(OPEN_ISSUE, {
    ...linear,
    react: (_: string, { content, on }: { content: string; on: boolean }) => {
      if (refuse) return new Refusal();
      if (content === "heart") linear.get().reactions = [reacted("heart", on ? 2 : 1, on)] as never;
    },
  });
  assert.equal(reaction("eyes", 1)?.getAttribute("aria-pressed"), "true");
  await click(reaction("heart", 1));
  assert.deepEqual(of("react"), [["i1", { content: "heart", on: true }]]);
  assert.equal(reaction("heart", 2)?.getAttribute("aria-pressed"), "true");
  refuse = true;
  await click(named(msg("issues.reaction.add")));
  await click(named(msg("issues.reaction.rocket")));
  assert.deepEqual(of("react").at(-1), ["i1", { content: "rocket", on: true }]);
  assert.equal(reaction("rocket", 1), undefined);
  shows(msg("issues.action_failed"));
  hides("raw");
});

void test("a reaction to an older comment stays after the issue is read again", async () => {
  const older = {
    id: "e1",
    author: "ada",
    createdAt: "2026-01-01T00:00:00Z",
    kind: "comment",
    body: "Before",
    reactions: [reacted("laugh", 1)],
  };
  let refuse = false;
  await mount(OPEN_ISSUE, {
    ...tracker({ olderCursor: "c9", can: ["react"] }),
    olderComments: () => ({ events: [older], olderCursor: null }),
    react: () => (refuse ? new Refusal() : null),
  });
  await click(named("Load older comments"));
  await click(reaction("laugh", 1));
  assert.deepEqual(of("react"), [["i1", { comment: "e1", content: "laugh", on: true }]]);
  assert.ok(reaction("laugh", 2));
  refuse = true;
  await click(reaction("laugh", 2));
  assert.deepEqual(of("react").at(-1), ["i1", { comment: "e1", content: "laugh", on: false }]);
  assert.ok(reaction("laugh", 2));
});

void test("without the right to react the reactions show, and a press sends nothing", async () => {
  await mount(OPEN_ISSUE, tracker({ can: [], reactions: [reacted("heart", 3)] }));
  await click(reaction("heart", 3));
  assert.deepEqual(of("react"), []);
  assert.equal(named(msg("issues.reaction.add")), undefined);
});

/** Opens a select with the keyboard and chooses one item. */
async function pick(label: string, item: string) {
  const id = [...document.querySelectorAll("label")].find((el) => el.textContent === label)?.htmlFor;
  const trigger = id && document.getElementById(id);
  assert.ok(trigger, `the select "${label}" shows`);
  React.act(() => {
    trigger.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  await settle();
  await click(named(item));
}

void test("a template fills the new issue, keeps the user's words, and sends its labels", async () => {
  const bug = { key: "bug", name: "Bug", about: "", title: "[Bug] ", body: "Steps", labels: ["bug"], assignees: ["ada"] };
  const idea = { ...bug, key: "idea", name: "Idea", title: "[Idea] ", body: "Why", labels: [], assignees: [] };
  const links = [{ name: "Ask in the forum", about: "", url: "https://example.test/forum" }];
  await mount(<IssuesPage />, {
    list: () => page([issue(2)]),
    templates: (place: string) =>
      place === "p1" ? { templates: [bug, idea], links, blank: false } : { templates: [], links: [], blank: true },
    create: () => new Refusal(),
  });
  await click(named("New issue"));
  const title = () => document.querySelector<HTMLInputElement>("[role=dialog] input")!;
  const body = () => document.querySelector<HTMLTextAreaElement>("[role=dialog] textarea")!;
  assert.equal(named("Ask in the forum")?.getAttribute("href"), links[0]!.url);
  await write(title(), "Mine");
  // The repository takes no issue without a template.
  assert.equal((named("Create issue") as HTMLButtonElement).disabled, true);
  await pick(msg("issues.template.label"), "Bug");
  assert.deepEqual([title().value, body().value], ["Mine", "Steps"]);
  await pick(msg("issues.template.label"), "Idea");
  assert.deepEqual([title().value, body().value], ["Mine", "Why"]);
  await pick(msg("issues.template.label"), "Bug");
  await click(named("Create issue"));
  assert.deepEqual(of("create").at(-1), [
    { repository: "p1", title: "Mine", body: "Steps", labels: ["bug"], assignees: ["ada"] },
  ]);
  await pick("Repository", "o/app (two.test)");
  assert.deepEqual(of("templates").at(-1), ["p2"]);
  assert.deepEqual([title().value, body().value], ["Mine", ""]);
  hides("Ask in the forum");
  await click(named("Create issue"));
  assert.deepEqual(of("create").at(-1), [{ repository: "p2", title: "Mine", body: "" }]);
});

void test("templates that do not load say so, and the issue can still be created", async () => {
  await mount(<IssuesPage />, { list: () => page([issue(2)]), templates: () => new Refusal() });
  await click(named("New issue"));
  shows(msg("issues.template.failed"));
  await write(document.querySelector("[role=dialog] input"), "Mine");
  assert.equal((named("Create issue") as HTMLButtonElement).disabled, false);
});

const LINEAR = {
  tracker: "linear",
  accountId: null as string | null,
  name: "Linear",
  keyUrl: "https://example.test/keys",
  fields: [] as object[],
  connected: false,
  person: null as string | null,
  scopes: [] as object[],
};
const JIRA = {
  ...LINEAR,
  tracker: "jira",
  name: "Jira",
  fields: [
    { key: "site", example: "team.example.test", value: "" },
    { key: "email", example: "you@example.test", value: "" },
  ],
};
const TEAMS = [
  { key: "ENG", name: "Engineering" },
  { key: "OPS", name: "Operations" },
];
const FOLDER = { id: "f1", path: "/work/app", bound: null as object | null };
const sent = (method: string) =>
  calls.filter(([name]) => name === `issueTrackers/${method}`).map(([, ...args]) => args);
const inTracker = (key: string, name = "Linear") => msg(key as never, { tracker: name });

void test("a tracker connects with a key that leaves the page, and a refused key says why", async () => {
  let answer: unknown = new Refusal("rejected");
  let list = { accounts: [LINEAR, JIRA], folders: [FOLDER] };
  await mount(<IssueTrackersSection />, {
    "issueTrackers/list": () => list,
    "issueTrackers/connect": () => answer,
  });
  shows("Linear");
  const connect = msg("issues.trackers.connect");
  await click(named(connect));
  const key = () => document.querySelector<HTMLInputElement>("input[type=password]");
  const save = () => document.querySelector<HTMLButtonElement>("button[type=submit]");
  assert.equal(save()!.disabled, true);
  await write(key(), "fake-key");
  await click(save());
  assert.deepEqual(sent("connect"), [[{ tracker: "linear", key: "fake-key" }]]);
  assert.equal(key()!.value, "");
  shows(msg("issues.trackers.rejected"));
  assert.ok(!document.body.innerHTML.includes("fake-key"));
  hides("raw");
  answer = null;
  list = { ...list, accounts: [{ ...LINEAR, connected: true, person: "Ada", scopes: TEAMS }, JIRA] };
  await write(key(), "fake-key-2");
  await click(save());
  assert.equal(key(), null);
  assert.ok(!document.body.innerHTML.includes("fake-key"));
  shows(msg("issues.trackers.none_linked", { person: "Ada" }));
  // Jira needs its fields before the key goes out.
  await click(named(connect));
  await write(key(), "fake-key-3");
  assert.equal(save()!.disabled, true);
  const [site, email] = document.querySelectorAll<HTMLInputElement>("form input");
  await write(site, " team.example.test ");
  await write(email, "ada@example.test");
  await click(save());
  assert.deepEqual(sent("connect").at(-1), [
    { tracker: "jira", key: "fake-key-3", fields: { site: "team.example.test", email: "ada@example.test" } },
  ]);
});

void test("a folder takes teams in the order of the choice, and a refused choice goes back", async () => {
  let refuse = false;
  const account = { ...LINEAR, connected: true, person: "Ada", scopes: TEAMS };
  let bound: object | null = null;
  await mount(<IssueTrackersSection />, {
    "issueTrackers/list": () => ({ accounts: [account], folders: [{ ...FOLDER, bound }] }),
    "issueTrackers/bind": ({ scopes }: { scopes: string[] }) => {
      if (refuse) return new Refusal();
      bound = { tracker: "linear", accountId: null, scopes };
    },
  });
  const trigger = msg("issues.trackers.pick_aria", { tracker: "Linear", folder: "app" });
  const row = (n: number) => document.querySelectorAll("[role^=menuitem]")[n];
  await openMenu(trigger);
  await click(row(1));
  await click(row(0));
  assert.deepEqual(sent("bind"), [
    [{ folder: "f1", tracker: "linear", scopes: ["OPS"] }],
    [{ folder: "f1", tracker: "linear", scopes: ["OPS", "ENG"] }],
  ]);
  refuse = true;
  await click(row(0));
  await closeMenu();
  shows("Operations, Engineering");
  shows(msg("issues.trackers.bind_failed"));
});

void test("a second account is added beside the first, and each account disconnects alone", async () => {
  const first = { ...LINEAR, connected: true, person: "Ada" };
  const second = { ...first, accountId: "a2", name: "Linear 2", person: null };
  await mount(<IssueTrackersSection />, {
    "issueTrackers/list": () => ({ accounts: [first, second], folders: [] }),
    "issueTrackers/connect": () => new Refusal("duplicate"),
  });
  shows(msg("issues.trackers.refused"));
  await click(named(inTracker("issues.trackers.add_account")));
  await write(document.querySelector("input[type=password]"), "fake-key");
  await click(document.querySelector("button[type=submit]"));
  assert.deepEqual(sent("connect"), [[{ tracker: "linear", add: true, key: "fake-key" }]]);
  shows(msg("issues.trackers.duplicate"));
  const rows = document.querySelectorAll("section > ul > li");
  await click(named(inTracker("issues.trackers.disconnect", "Linear 2"), rows[1]));
  assert.deepEqual(sent("disconnect"), [[{ tracker: "linear", accountId: "a2" }]]);
});

void test("the trackers say when they do not load, and show nothing when the engine is off", async () => {
  let failed = true;
  await mount(<IssueTrackersSection />, {
    "issueTrackers/list": () => (failed ? new Refusal() : { accounts: [LINEAR], folders: [] }),
  });
  shows(msg("issues.trackers.load_failed"));
  hides("raw");
  failed = false;
  await click(named("Try again"));
  shows("Linear");
  unmount();
  await mount(<IssueTrackersSection />, { "issueTrackers/list": () => new Refusal("off") });
  assert.ok(!document.querySelector("[data-setup=issue-trackers]"));
});

/** The controls are on in the app, and off or absent with a pairing link that only reads. */
async function offWhenOnlyReading(show: () => Promise<void>, names: string[]) {
  const on = (name: string) => named(name)?.matches(":enabled") ?? false;
  await show();
  assert.deepEqual(names.filter((name) => !on(name)), [], "on in the app");
  unmount();
  const page = dom.window as unknown as { __APP_ENV__: object };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  try {
    await show();
    assert.deepEqual(names.filter(on), [], "on with a link that only reads");
  } finally {
    unmount();
    page.__APP_ENV__ = before;
  }
}

void test("a link that only reads shows an issue, and changes nothing in it", async () => {
  await offWhenOnlyReading(async () => {
    await mount(OPEN_ISSUE, tracker());
    shows("The body.");
  }, ["Close", "Edit title and description", "Change labels", "Change who is assigned"]);
  await offWhenOnlyReading(async () => {
    await mount(<IssuesPage />, { list: () => page([issue(1)]) });
    shows("Issue number 1");
  }, [msg("issues.new")]);
});
