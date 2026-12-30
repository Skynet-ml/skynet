/*
 * Mounts the workflows page, the run of a chat and the count of the sidebar on a fake engine in jsdom.
 * workflows.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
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
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  Window: dom.window.Window,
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
const { EditorView } = await import("@codemirror/view");
const { PaneHost } = await import("@/features/artifacts/components/PaneHost");
const { ChatRun, WorkflowsPage, useWaitingWorkflows } = await import("./index");

after(() => dom.window.close());

const settle = (ms = 30) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));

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
/** Sends one more list on the open `watch` stream. */
let push = (_value: unknown) => {};
let calls: Array<[string, ...unknown[]]> = [];
const of = (name: string) =>
  calls.filter(([each]) => each === `workflows/${name}`).map(([, ...args]) => args);
const pushed: string[] = [];
let unmount = () => {};
afterEach(() => unmount());

/** Shows a part of the feature on a fake engine. A `Refusal` refuses the call. */
async function mount(node: React.ReactNode, answers: Record<string, Answer>) {
  calls = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/local/engine/status"))
      return Response.json({ state: "ready", message: null });
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({}, { status: 404 });
    const { args } = JSON.parse(String(init?.body)) as { args: never[] };
    calls.push([name, ...args]);
    const method = name.replace("workflows/", "");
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
          const send = (next: unknown) =>
            controller.enqueue(
              new TextEncoder().encode(`${JSON.stringify({ type: "value", value: next })}\n`),
            );
          if (method === "watch") push = send;
          if (value !== undefined) send(value);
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

const at = "2026-01-01T00:00:00Z";
const run = (id: string, more: object = {}) => ({
  id,
  title: `Run ${id}`,
  workflow: "release",
  status: "running",
  detail: null,
  result: null,
  retired: false,
  step: null,
  stepsDone: 1,
  startedAt: at,
  updatedAt: at,
  endedAt: null,
  ...more,
});
const question = (more: object = {}) => ({
  runId: "r1",
  name: "ship",
  title: "Ship it?",
  body: null,
  choices: [
    { value: "yes", description: null, needsReason: false },
    { value: "no", description: null, needsReason: true },
  ],
  askedAt: at,
  chatId: "t1",
  ...more,
});
const LIST = {
  runs: [
    run("r1"),
    run("r2", { status: "paused", workflow: "nightly", step: "build", detail: "It broke" }),
    run("r3", { status: "skipped", workflow: "nightly" }),
  ],
  questions: [question()],
  workflows: [{ name: "release", triggers: ["manual"] }],
  filesRevision: 1,
};
const step = {
  name: "Write notes",
  kind: "agent",
  status: "running",
  attempts: 1,
  detail: null,
  output: null,
  agent: { chatId: "t1", account: "claudeAgent" },
  ahead: null,
  wakesAt: null,
  startedAt: at,
  endedAt: null,
};
const file = (name: string, source: string, more: object = {}) => ({
  name,
  source,
  workflows: ["release"],
  problems: [],
  ...more,
});
const folder = (...files: object[]) => ({
  directory: "/work/flows",
  template: 'workflow("my-workflow")',
  files,
});
const detailOf = (id: string) => ({
  run: LIST.runs.find((each) => each.id === id) ?? run(id),
  steps: [step],
  links: [],
  questions: LIST.questions.filter(({ runId }) => runId === id),
});
/** A fake engine with workflows turned on. */
const engine = (more: Record<string, Answer> = {}): Record<string, Answer> => ({
  enabled: () => true,
  watch: () => LIST,
  files: () => folder(file("release.ts", "one")),
  run: detailOf,
  ...more,
});
const tab = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role=radio], [role=tab]")].find((el) =>
    new RegExp(`^${name}\\s*\\d*$`).test((el.textContent ?? "").trim()),
  );
const row = (text: string) =>
  [...document.querySelectorAll<HTMLElement>("li button")].find((el) => el.textContent?.includes(text));
const editor = () => {
  const view = EditorView.findFromDOM(document.querySelector<HTMLElement>(".cm-editor")!);
  assert.ok(view, "the editor shows");
  return view;
};
async function type(text: string) {
  React.act(() => {
    const view = editor();
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: text } });
  });
  await settle();
}
async function openFile(answers: Record<string, Answer>) {
  await mount(<WorkflowsPage />, answers);
  await click(tab("Files"));
  await click(row("release.ts"));
  // The editor is a lazy bundle.
  for (let n = 0; n < 40 && !document.querySelector(".cm-editor"); n++) await settle(100);
}

test("workflows that are off turn on from the page", async () => {
  let on = false;
  await mount(<WorkflowsPage />, engine({ enabled: (next?: boolean) => (on = next ?? on) }));
  shows("Workflows are off");
  assert.equal(of("watch").length, 0);
  await click(named("Turn on workflows"));
  assert.deepEqual(of("enabled").at(-1), [true]);
  shows("Ship it?");
});

test("a page that did not load loads again", async () => {
  let fails = true;
  await mount(<WorkflowsPage />, engine({ enabled: () => (fails ? new Refusal() : true) }));
  shows("Couldn't load the workflows");
  hides("raw");
  fails = false;
  await click(named("Try again"));
  shows("Ship it?");
});

test("an answer that fails can be sent again, and its reason stays", async () => {
  let fails = true;
  let answered = false;
  await mount(
    <WorkflowsPage />,
    engine({
      answer: () => {
        if (fails) return new Refusal();
        answered = true;
      },
      run: (id: string) => ({
        ...detailOf(id),
        questions: [question(answered ? { answer: { value: "no", reason: "Too soon", at } } : {})],
      }),
    }),
  );
  await click(row("Run r1"));
  shows("Write notes");
  const no = () => [...document.querySelectorAll("button")].find((el) => el.textContent?.trim().endsWith("no"));
  await click(no());
  shows("needs a reason");
  assert.equal(of("answer").length, 0);
  await write(document.querySelector("textarea"), "Too soon");
  await click(no());
  shows("was not sent");
  hides("raw");
  assert.equal(document.querySelector("textarea")?.value, "Too soon");
  fails = false;
  await click(no());
  assert.deepEqual(of("answer").at(-1), ["r1", "ship", "no", "Too soon"]);
  assert.equal(document.querySelector("textarea"), null);
});

test("a run that does not stop tells the user", async () => {
  await mount(<WorkflowsPage />, engine({ cancel: () => new Refusal() }));
  await click(row("Run r1"));
  await click(named("Stop the run"));
  await click([...document.querySelectorAll("[role=alertdialog] button, [role=dialog] button")].find((el) => el.textContent === "Stop the run"));
  assert.deepEqual(of("cancel"), [["r1"]]);
  shows("The run did not stop.");
});

test("the filter shows one workflow, and skipped runs only on request", async () => {
  await mount(<WorkflowsPage />, engine());
  await click(tab("Runs"));
  shows("Run r1");
  hides("Run r3");
  await openMenu("Filter runs");
  await click(named("nightly"));
  hides("Run r1");
  shows("Run r2");
  await openMenu("Filter runs");
  await click(named("Show skipped runs"));
  shows("Run r3");
  await openMenu("Filter runs");
  await click(named("All workflows"));
  shows("Run r1");
});

test("a save that fails keeps the text, and a refused one shows why", async () => {
  let answer: unknown = new Refusal();
  let source = "one";
  await openFile(
    engine({
      files: () => folder(file("release.ts", source)),
      saveFile: (_name: string, text: string) => {
        if ((answer as { saved?: boolean }).saved) source = text;
        return answer;
      },
    }),
  );
  await type("two");
  await click(named("Save"));
  shows("The file was not saved. Try again.");
  assert.equal(editor().state.doc.toString(), "two");
  answer = { saved: false, problems: [{ message: "Unexpected token", line: 3 }] };
  await click(named("Save"));
  shows("it cannot run");
  shows("Unexpected token");
  answer = { saved: true, problems: [] };
  await click(named("Save"));
  assert.deepEqual(of("saveFile").at(-1), ["release.ts", "two"]);
  hides("Unexpected token");
  shows("Saved and in use");
});

test("a file that changes on the disk does not take the user's text away", async () => {
  let source = "one";
  await openFile(engine({ files: () => folder(file("release.ts", source))}));
  await type("mine");
  source = "theirs";
  React.act(() => push({ ...LIST, filesRevision: 2 }));
  await settle();
  shows("The file changed on disk while you were editing.");
  assert.equal(editor().state.doc.toString(), "mine");
  await click(named("Drop my changes and load the new version"));
  // The editor holds a new text back for a moment after the user types.
  await settle(400);
  assert.equal(editor().state.doc.toString(), "theirs");
  hides("The file changed on disk");
});

test("a file is deleted after a question, and a refusal keeps it", async () => {
  let gone = false;
  let refuses = true;
  await openFile(
    engine({
      files: () => (gone ? folder() : folder(file("release.ts", "one"))),
      deleteFile: () => {
        gone = !refuses;
        return { saved: gone, problems: [] };
      },
    }),
  );
  const confirm = async (name: string) =>
    click([...document.querySelectorAll("[role=alertdialog] button, [role=dialog] button")].find((el) => el.textContent === name));
  await click(named("Delete file"));
  shows("Delete this file?");
  await confirm("Keep it");
  assert.equal(of("deleteFile").length, 0);
  await click(named("Delete file"));
  await confirm("Delete file");
  shows("release.ts was not deleted because");
  assert.ok(row("release.ts"));
  refuses = false;
  await click(row("release.ts"));
  await click(named("Delete file"));
  await confirm("Delete file");
  assert.deepEqual(of("deleteFile"), [["release.ts"], ["release.ts"]]);
  assert.equal(row("release.ts"), undefined);
});

test("a new file gets a workflow with its own name", async () => {
  const files = [file("release.ts", "one")];
  await mount(
    <WorkflowsPage />,
    engine({
      files: () => folder(...files),
      saveFile: (name: string, source: string) => {
        files.push(file(name, source));
        return { saved: true, problems: [] };
      },
    }),
  );
  await click(tab("Files"));
  await click(named("New workflow file"));
  await write(field("File name"), "../bad");
  shows("Use only English letters");
  await write(field("File name"), "weekly");
  await click(named("Create"));
  assert.deepEqual(of("saveFile"), [["weekly.ts", 'workflow("weekly")']]);
  assert.equal(document.querySelector("h2")?.textContent, "weekly.ts");
});

test("a chat shows the run that it belongs to", async () => {
  await mount(<ChatRun chatId="t1" />, engine({ runOfChat: () => "r1" }));
  assert.deepEqual(of("runOfChat")[0], ["t1"]);
  shows("Write notes");
  shows("Ship it?");
  unmount();
  await mount(<ChatRun chatId="t2" />, engine({ runOfChat: () => null }));
  shows("This chat is not part of a workflow");
  unmount();
  await mount(<ChatRun chatId="t3" />, engine({ runOfChat: () => "old" }));
  shows("Run old");
});

test("the pane offers the workflow only to a chat that has a run", async () => {
  const pane = (key: string) => <PaneHost changes={null} chatKey={key} conversationId={key} saved={{ tabs: [], active: null }} />;
  await mount(pane("t1"), engine({ runOfChat: () => "r1" }));
  await click(named("Workflow"));
  shows("Write notes");
  unmount();
  await mount(pane("t2"), engine({ runOfChat: () => null }));
  assert.deepEqual(of("runOfChat")[0], ["t2"]);
  assert.equal(named("Workflow"), undefined);
});

test("the sidebar counts what waits for the user, only while local pages show", async () => {
  const Count = ({ on }: { on: boolean }) => <output>{useWaitingWorkflows(on)}</output>;
  await mount(<Count on />, { watchCount: () => 2 });
  assert.equal(document.querySelector("output")?.textContent, "2");
  unmount();
  await mount(<Count on={false} />, { watchCount: () => 2 });
  assert.equal(document.querySelector("output")?.textContent, "0");
  assert.deepEqual(calls, []);
});
