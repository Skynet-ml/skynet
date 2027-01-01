/*
 * Mounts the workflows page, the run of a chat and the count of the sidebar on a fake engine in jsdom.
 * workflows.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { PAIRED_ENV, READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";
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
const { SearchParamsContext } =
  await import("next/dist/shared/lib/hooks-client-context.shared-runtime");
const { ToastContainer } = await import("react-toastify");
const { EditorView } = await import("@codemirror/view");
const { msg } = await import("@/shared/lib/messages");
const { PaneHost } = await import("@/features/artifacts/components/PaneHost");
const { openPaneTab, parsePaneTabs } = await import("@/features/artifacts/tabs/registry");
const { ChatRun, RunsAbout, WorkflowsPage, useWaitingWorkflows } = await import("./index");
const { useRunDetail } = await import("./hooks/use-workflows");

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
/** Sends one more update on the open stream of a chat. */
let say = (_value: unknown) => {};
let calls: Array<[string, ...unknown[]]> = [];
const of = (name: string) =>
  calls.filter(([each]) => each === `workflows/${name}`).map(([, ...args]) => args);
const pushed: string[] = [];
let unmount = () => {};
afterEach(() => unmount());

/** Shows a part of the feature on a fake engine. A `Refusal` refuses the call. */
async function mount(node: React.ReactNode, answers: Record<string, Answer>, query = "") {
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
        { code: value.reason && value.reason !== "input" ? "disconnected" : "refused", message: "raw", reason: value.reason },
        { status: 409 },
      );
    if (!/\/watch|stream\/open/.test(name)) return Response.json({ result: value ?? null });
    return new Response(
      new ReadableStream({
        start(controller) {
          const send = (next: unknown) =>
            controller.enqueue(
              new TextEncoder().encode(`${JSON.stringify({ type: "value", value: next })}\n`),
            );
          if (method === "watch") push = send;
          if (method === "stream/open") say = send;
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
          <SearchParamsContext.Provider value={new URLSearchParams(query)}>
            {node}
          </SearchParamsContext.Provider>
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
  version: 3,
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
  children: [] as object[],
  parent: null as object | null,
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

void test("workflows that are off turn on from the page", async () => {
  let on = false;
  await mount(<WorkflowsPage />, engine({ enabled: (next?: boolean) => (on = next ?? on) }));
  shows("Workflows are off");
  assert.equal(of("watch").length, 0);
  await click(named("Turn on workflows"));
  assert.deepEqual(of("enabled").at(-1), [true]);
  shows("Ship it?");
});

void test("a page that did not load loads again", async () => {
  let fails = true;
  await mount(<WorkflowsPage />, engine({ enabled: () => (fails ? new Refusal() : true) }));
  shows("Couldn't load the workflows");
  hides("raw");
  fails = false;
  await click(named("Try again"));
  shows("Ship it?");
});

void test("an answer that fails can be sent again, and its reason stays", async () => {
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

void test("a run that does not stop tells the user", async () => {
  await mount(<WorkflowsPage />, engine({ cancel: () => new Refusal() }));
  await click(row("Run r1"));
  await click(named("Stop the run"));
  await click([...document.querySelectorAll("[role=alertdialog] button, [role=dialog] button")].find((el) => el.textContent === "Stop the run"));
  assert.deepEqual(of("cancel"), [["r1"]]);
  shows("The run did not stop.");
});

void test("the filter shows one workflow, and skipped runs only on request", async () => {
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

void test("a save that fails keeps the text, and a refused one shows why", async () => {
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

void test("a file that changes on the disk does not take the user's text away", async () => {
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

void test("a file is deleted after a question, and a refusal keeps it", async () => {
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

void test("a new file gets a workflow with its own name", async () => {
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

void test("a pull request or an issue shows the runs about it, and a link opens one", async () => {
  const about = { runs: [run("r1"), run("r2", { status: "completed", title: "Old run" })], questions: [question()] };
  await mount(<RunsAbout url="https://github.com/acme/api/issues/9" issue="i9" />, engine({ about: () => about }));
  assert.deepEqual(of("about"), [["https://github.com/acme/api/issues/9", "i9"]]);
  const section = document.querySelector('section[aria-label="Workflow runs"]');
  const links = [...(section?.querySelectorAll("a") ?? [])];
  assert.deepEqual(links.map((link) => link.getAttribute("href")), ["/workflows?run=r1", "/workflows?run=r2"]);
  assert.match(links[0]!.textContent!, /Run r1.*Ship it\?.*release/);
  assert.ok(links[0]!.querySelector('[aria-label="Asks you"]'));
  assert.ok(links[1]!.querySelector('[aria-label="Done"]'));
  unmount();
  await mount(<RunsAbout url="https://github.com/acme/api/pull/7" />, engine({ about: () => new Refusal("off") }));
  assert.equal(document.querySelector("section h3"), null);
  unmount();
  await mount(<WorkflowsPage />, engine(), "run=r2");
  assert.deepEqual(of("run")[0], ["r2"]);
  shows("It broke");
});

void test("a chat shows the run that it belongs to", async () => {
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

void test("the pane offers the workflow only to a chat that has a run", async () => {
  const pane = (key: string) => <PaneHost changes={null} chatKey={key} conversationId={key} saved={{ tabs: [], active: null }} />;
  await mount(pane("t1"), engine({ runOfChat: () => "r1" }));
  await click(named("Workflow"));
  shows("Write notes");
  unmount();
  await mount(pane("t2"), engine({ runOfChat: () => null }));
  assert.deepEqual(of("runOfChat")[0], ["t2"]);
  assert.equal(named("Workflow"), undefined);
});

void test("a paired browser has no tab that reads the owner's account", async () => {
  const pane = <PaneHost changes={null} chatKey="t5" conversationId="t5" saved={{ tabs: [], active: null }} />;
  const account = ["Setup", "Data", "Optimizations", "Artifacts"];
  const env = dom.window as unknown as { __APP_ENV__: object };
  const before = env.__APP_ENV__;
  await mount(pane, engine({ runOfChat: () => null }));
  for (const name of account) assert.ok(named(name), name);
  unmount();
  try {
    for (const pairing of [PAIRED_ENV, READ_ONLY_ENV]) {
      env.__APP_ENV__ = pairing;
      await mount(pane, engine({ runOfChat: () => null }));
      assert.equal(Boolean(named("Terminal")), pairing === PAIRED_ENV, "a terminal needs its own permission");
      for (const name of account) assert.equal(named(name), undefined, name);
      unmount();
    }
  } finally {
    env.__APP_ENV__ = before;
  }
});

void test("a paired browser keeps the owner's saved tabs, in their place, when it saves", async () => {
  const tab = (kind: string, ref: string | null = null) => ({
    id: ref ? `${kind}:${ref}` : kind, kind, ref, pinned: false, preview: false,
  });
  const ds = "0b0f4c0e-1111-4222-8333-444455556666";
  const saved = parsePaneTabs({
    tabs: [tab("setup"), tab("subagents"), tab("data", ds), tab("optimizations"), tab("details"), tab("library")],
    active: "subagents",
  });
  assert.equal(saved.tabs.length, 6);
  const saves: Array<{ tabs: Array<{ id: string }> }> = [];
  const env = dom.window as unknown as { __APP_ENV__: object };
  const before = env.__APP_ENV__;
  env.__APP_ENV__ = { localMode: true, paired: true, apiUrl: "/_api" };
  try {
    await mount(
      <PaneHost changes={null} chatKey="t6" conversationId="t6" saved={saved} onTabsChange={(tabs) => saves.push(tabs as never)} />,
      engine({ runOfChat: () => null }),
    );
    React.act(() => void openPaneTab({ kind: "tasks", ref: null, preview: false }));
    await settle();
    unmount();
  } finally {
    env.__APP_ENV__ = before;
  }
  assert.deepEqual(saves.at(-1)?.tabs.map((t) => t.id).filter((id) => id !== "tasks"), [
    "setup", "subagents", `data:${ds}`, "optimizations", "details", "library",
  ]);
  assert.ok(saves.at(-1)?.tabs.some((t) => t.id === "tasks"));
});

void test("the sidebar counts what waits for the user, only while local pages show", async () => {
  const Count = ({ on }: { on: boolean }) => <output>{useWaitingWorkflows(on)}</output>;
  await mount(<Count on />, { watchCount: () => 2 });
  assert.equal(document.querySelector("output")?.textContent, "2");
  unmount();
  await mount(<Count on={false} />, { watchCount: () => 2 });
  assert.equal(document.querySelector("output")?.textContent, "0");
  assert.deepEqual(calls, []);
});

void test("a workflow starts by hand with its input, and the new run opens before the list has it", async () => {
  const answers: unknown[] = [new Refusal("input"), new Refusal(), "new"];
  await mount(<WorkflowsPage />, engine({ start: () => answers.shift() }));
  await click(named("Start a workflow"));
  const input = () => document.querySelector("textarea");
  await write(input(), "[1]");
  await click(named("Start"));
  shows("The input must be a valid JSON object.");
  assert.equal(of("start").length, 0);
  await write(input(), '{"tag":"v1"}');
  await click(named("Start"));
  shows("The workflow does not take this input.");
  await click(named("Start"));
  shows("The workflow did not start.");
  hides("raw");
  await click(named("Start"));
  assert.deepEqual(of("start").at(-1), ["release", '{"tag":"v1"}']);
  assert.equal(document.querySelector("[role=dialog]"), null);
  assert.equal(document.querySelector("h2")?.textContent, "Run new");
});

void test("a draft does not start, the saved file does", async () => {
  await openFile(engine({ start: () => "new" }));
  const starts = () => [...document.querySelectorAll<HTMLButtonElement>('[aria-label="Start a workflow"]')].at(-1);
  await type("two");
  assert.equal(starts()?.disabled, true);
  await type("one");
  await click(starts());
  await click(named("Start"));
  assert.deepEqual(of("start"), [["release"]]);
});

void test("the settings keep a number of skipped runs", async () => {
  let kept = 500;
  await mount(<WorkflowsPage />, engine({ skippedKept: (next?: number) => (kept = next ?? kept) }));
  await click(named("Workflow settings"));
  assert.equal((field("Skipped runs to keep") as HTMLInputElement).value, "500");
  await write(field("Skipped runs to keep"), "20");
  await click(named("Save"));
  assert.deepEqual(of("skippedKept").at(-1), [20]);
  assert.equal(kept, 20);
});

void test("workflows turn off only after a question, and a refusal keeps them on", async () => {
  let refuses = true;
  await mount(
    <WorkflowsPage />,
    engine({
      enabled: (next?: boolean) => (next === false && refuses ? new Refusal() : (next ?? true)),
      skippedKept: () => 500,
    }),
  );
  await click(named("Workflow settings"));
  await click(named("Turn off workflows"));
  shows("Turn off workflows?");
  assert.equal(of("enabled").filter(([on]) => on === false).length, 0);
  await click(named("Turn off workflows"));
  shows("Workflows did not turn off.");
  refuses = false;
  await click(named("Turn off workflows"));
  shows("Workflows are off");
});

void test("a run shows its version, its parent and the runs that it started", async () => {
  const child = run("kid", { title: "Child run", parentStep: "Write notes" });
  const lost = run("lost", { title: "Lost run", parentStep: "gone" });
  await mount(
    <WorkflowsPage />,
    engine({
      run: (id: string) => ({
        ...detailOf(id),
        run: id === "kid" ? { ...child, parentId: "r1" } : run(id),
        children: id === "r1" ? [child, lost] : [],
        parent: id === "kid" ? { id: "r1", title: "Run r1" } : null,
      }),
    }),
  );
  await click(tab("Runs"));
  await click(row("Run r1"));
  shows("Version 3");
  shows("Lost run");
  await click(row("Child run"));
  assert.equal(document.querySelector("h2")?.textContent, "Child run");
  await click(named("Part ofRun r1"));
  assert.equal(document.querySelector("h2")?.textContent, "Run r1");
});

void test("a read of the last run does not stop the read of the open one", async () => {
  let release = () => {};
  const waits = new Promise<void>((done) => (release = done));
  let open = (_id: string) => {};
  let detail!: ReturnType<typeof useRunDetail>;
  function Detail() {
    const [id, setId] = React.useState("r1");
    open = setId;
    detail = useRunDetail(id, "");
    return null;
  }
  await mount(
    <Detail />,
    engine({ run: async (id: string) => (id === "r2" && (await waits), detailOf(id)) }),
  );
  // A change of the first run answers after the user opened the second one.
  const readFirst = detail.read;
  React.act(() => open("r2"));
  await React.act(() => readFirst());
  release();
  await settle();
  assert.equal(detail.load, "ready");
  assert.equal(detail.detail?.run.id, "r2");
});

void test("a running step shows what its agent says", async () => {
  await mount(<ChatRun chatId="t9" />, engine({ runOfChat: () => "r1", "stream/open": () => undefined }));
  const words = (chunk: string) => ({ type: "frame", turnId: "t", sequence: 1, frame: { event: "message_patch", data: { chunk } } });
  await React.act(async () => say(words("I read the ")));
  await React.act(async () => say(words("**notes**")));
  await settle();
  assert.equal(field("What the agent says now")?.textContent, "I read the notes");
  await React.act(async () => say({ type: "error", error: { code: "not_found", message: "raw" } }));
  await settle();
  shows("This chat is no longer there.");
  hides("raw");
});

const cliAgent = (name: string, state: string, more: object = {}) => ({
  name,
  state,
  phase: null,
  chatId: null,
  startedAt: null,
  completedAt: null,
  cached: false,
  ...more,
});
const cliFlow = (more: object = {}) => ({
  id: "s1",
  name: "audit",
  running: false,
  failed: false,
  stopped: false,
  startedAt: null,
  completedAt: null,
  phases: [],
  agents: [],
  hasScript: false,
  ...more,
});

void test("a workflow of the chat's CLI shows its phases, times and the chat of an agent", async () => {
  const ago = (seconds: number) => new Date(Date.now() - seconds * 1000).toISOString();
  const flow = cliFlow({
    running: true,
    startedAt: ago(125),
    phases: [{ index: 0 }, { index: 1, title: "Write" }],
    agents: [
      cliAgent("Reader", "completed", { phase: 0, chatId: "t reader", startedAt: ago(120), completedAt: ago(60), detail: "Two files" }),
      cliAgent("Old", "failed", { phase: 0, startedAt: ago(110), completedAt: ago(30) }),
      cliAgent("Writer", "running", { phase: 1, startedAt: ago(20) }),
      cliAgent("Reused", "completed", { phase: 1, cached: true }),
      cliAgent("Cut", "stopped", { startedAt: ago(20), completedAt: ago(15) }),
      cliAgent("Next", "queued"),
    ],
  });
  await mount(<ChatRun chatId="t1" />, { enabled: () => false, ofChat: () => [flow] });
  const phase = (title: string) =>
    [...document.querySelectorAll("button[aria-expanded]")].find((el) => el.textContent?.includes(title));
  const line = (name: string) =>
    [...document.querySelectorAll("li")].findLast((el) => el.textContent?.includes(name))?.textContent ?? "";

  shows("2:05 so far");
  shows("4 of 6 agents done");
  // A phase that ended starts closed. Its time goes from its first start to its last end.
  assert.equal(phase("Phase 1")?.getAttribute("aria-expanded"), "false");
  assert.match(phase("Phase 1")?.textContent ?? "", /2 of 2.*1:30/);
  assert.equal(phase("Write")?.getAttribute("aria-expanded"), "true");
  assert.match(line("Writer"), /0:2\d/);
  assert.match(line("Reused"), /Answer from an earlier run/);
  assert.match(line("Cut"), /0:05/);
  assert.equal(line("Next").includes(":"), false, "an agent that did not start has no time");
  assert.equal(document.querySelectorAll('[aria-label="Stopped"]').length, 1);

  const before = line("Writer");
  await settle(1_100);
  assert.notEqual(line("Writer"), before, "the time goes on");

  hides("Two files");
  await click(phase("Phase 1"));
  shows("Two files");
  assert.match(line("Reader"), /1:00/);
  await click(named("Reader"));
  assert.equal(pushed.at(-1), "/chat?chat=t%20reader");
  assert.equal(named("Writer"), undefined, "an agent without a chat is no link");
});

void test("a closed pane does not read the workflows of the chat's CLI, and reads them once when it opens", async (t) => {
  const waits = new Set<number>();
  const real = { set: globalThis.setTimeout, clear: globalThis.clearTimeout };
  let next = -1;
  t.mock.method(globalThis, "setTimeout", ((f: () => void, ms?: number) => {
    if (ms !== 5_000) return real.set(f, ms);
    waits.add(next);
    return next--;
  }) as never);
  t.mock.method(globalThis, "clearTimeout", ((id: number) => (waits.delete(id) ? undefined : real.clear(id))) as never);
  const clocks = new Set<unknown>();
  const { setInterval: start, clearInterval: stop } = dom.window;
  dom.window.setInterval = ((f: () => void, ms?: number) => {
    const id = start(f, ms);
    if (ms === 1_000) clocks.add(id);
    return id;
  }) as never;
  dom.window.clearInterval = ((id: number) => {
    clocks.delete(id);
    stop(id);
  }) as never;
  t.after(() => Object.assign(dom.window, { setInterval: start, clearInterval: stop }));
  let show: (shown: boolean) => void = () => {};
  function Pane() {
    const [shown, setShown] = React.useState(true);
    show = setShown;
    return <ChatRun chatId="t1" shown={shown} />;
  }
  let name = "audit";
  await mount(<Pane />, {
    enabled: () => false,
    ofChat: () => [cliFlow({ name, running: true, startedAt: at })],
  });
  assert.deepEqual([of("ofChat").length, waits.size, clocks.size], [1, 1, 1]);
  React.act(() => show(false));
  await settle();
  assert.deepEqual([of("ofChat").length, waits.size, clocks.size], [1, 0, 0]);
  shows("audit");
  name = "later";
  React.act(() => show(true));
  await settle();
  assert.deepEqual([of("ofChat").length, waits.size, clocks.size], [2, 1, 1]);
  shows("later");
});

void test("a stopped workflow of the chat's CLI does not say that it is done", async () => {
  const flow = cliFlow({ stopped: true, startedAt: at, completedAt: "2026-01-01T00:01:05Z" });
  await mount(<ChatRun chatId="t1" />, { enabled: () => false, ofChat: () => [flow] });
  shows("Took 1:05");
  assert.ok(field("Stopped"));
  assert.equal(field("Done"), null);
});

void test("the workflows of the chat's own CLI show, stop and show their script", async () => {
  const flow = cliFlow({
    running: true,
    agents: [cliAgent("Reader", "completed"), cliAgent("Writer", "running")],
    hasScript: true,
  });
  let fails = true;
  await mount(<ChatRun chatId="t1" />, {
    enabled: () => false,
    ofChat: () => [flow],
    chatScript: () => (fails ? new Refusal() : { source: "await agent()", truncated: true }),
  });
  shows("1 of 2 agents done");
  hides("Workflows are off");
  await click(named(buildActiveCatalog("en")["workflows.stop"]!));
  assert.deepEqual(calls.find(([name]) => name === "turns/stopSubagent"), ["turns/stopSubagent", "t1", "s1"]);
  await click(named("Show script"));
  shows("The script did not load.");
  fails = false;
  await click(named("Try again"));
  shows("only its first part shows");
  assert.deepEqual(of("chatScript").at(-1), ["t1", "s1"]);
});

void test("the pane offers the workflow to a chat whose own CLI ran one", async () => {
  await mount(
    <PaneHost changes={null} chatKey="t4" conversationId="t4" saved={{ tabs: [], active: null }} />,
    engine({ runOfChat: () => null, ofChat: () => [cliFlow()] }),
  );
  await click(named("Workflow"));
  shows("audit");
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

void test("a link that only reads shows a workflow file, and cannot save, delete or start it", async () => {
  const open: boolean[] = [];
  await offWhenOnlyReading(async () => {
    await openFile(engine());
    assert.equal(editor().state.doc.toString(), "one");
    open.push(!editor().state.readOnly);
  }, [msg("workflows.delete"), msg("workflows.start_title"), msg("workflows.new")]);
  assert.deepEqual(open, [true, false]);
});
