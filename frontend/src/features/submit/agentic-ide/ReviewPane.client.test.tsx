/*
 * node --test cannot load .tsx, so ReviewPane.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM, VirtualConsole } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { RepoFile } from "./review/lib";

// An error thrown in a page event handler does not reach the test; jsdom only
// reports it. Each test fails on the errors that its run reported.
const pageErrors: Error[] = [];
const virtualConsole = new VirtualConsole()
  .sendTo(console, { omitJSDOMErrors: true })
  .on("jsdomError", (error: Error) => pageErrors.push(error));
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/submit",
  pretendToBeVisual: true,
  virtualConsole,
});

Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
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
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  // A Node BroadcastChannel with a listener keeps the process alive after the
  // tests; next-auth's SessionProvider falls back to a no-op channel without one.
  BroadcastChannel: undefined,
  // A wide pane: the file list shows beside the diffs.
  ResizeObserver: class {
    constructor(private readonly callback: (entries: unknown[]) => void) {}
    observe() {
      this.callback([{ contentRect: { width: 1200 } }]);
    }
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
// jsdom does not lay out or scroll; CodeMirror measures text through ranges.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.HTMLElement.prototype.scrollTo = () => {};
dom.window.scrollTo = () => {};
const noRects = () => Object.assign([], { item: () => null });
const emptyRect = () => ({ top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0 });
dom.window.Range.prototype.getClientRects = noRects as never;
dom.window.Range.prototype.getBoundingClientRect = emptyRect as never;

const { createRoot } = await import("react-dom/client");
const { EditorView } = await import("@codemirror/view");
const { ReviewPane } = await import("./review/review-pane");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { AgenticIde } = await import("./AgenticIde");
const { DiffView, FileTree } = await import("./review/parts");
const { buildTree, diffLines, statusOf } = await import("./review/lib");
const { lineCommentId } = await import("@/shared/ui/agent/line-comments");
const {
  GeneralistPanelProvider,
  WizardStateProvider,
  useGeneralistPanelStateOptional,
  useWizardStateOptional,
} = await import("@/features/agent-panel");
const { SessionProvider } = await import("next-auth/react");
const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { DeviceClassProvider, useIsPhone } = await import("@/shared/hooks/use-device-class");

after(() => dom.window.close());
afterEach(() => {
  const errors = pageErrors.splice(0);
  assert.deepEqual(
    errors.map((error) => error.stack ?? error.message),
    [],
    "no uncaught page errors",
  );
});

type Props = React.ComponentProps<typeof ReviewPane>;
const noop = () => {};
const FILES: RepoFile[] = [
  { path: "src/a.py", before: "x = 1\ny = 2\n", after: "x = 1\ny = 3\n" },
  { path: "src/b.py", before: "", after: "print(1)\n" },
  { path: "README.md", before: "# Hi\n", after: "# Hi\n" },
];

function props(extra: Partial<Props> = {}): Props {
  return {
    files: FILES,
    request: null,
    readOnly: false,
    onEdit: noop,
    onOpenFile: noop,
    comments: [],
    ...extra,
  };
}

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  return {
    container,
    render: (next: React.ReactNode) => React.act(async () => root.render(next)),
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const click = (el: Element) =>
  React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
const byLabel = (root: ParentNode, label: string) =>
  [...root.querySelectorAll<HTMLElement>("[aria-label]")].filter(
    (el) => el.getAttribute("aria-label") === label,
  );
const header = (root: ParentNode, path: string) =>
  root.querySelector<HTMLElement>(`header[title="${path}"]`);
const editorView = (root: ParentNode) =>
  EditorView.findFromDOM(root.querySelector<HTMLElement>(".cm-editor")!)!;

async function openInTab(root: ParentNode, path: string) {
  const button = byLabel(header(root, path)!, "Open in tab")[0]!;
  await click(button);
}

async function typeInto(area: HTMLTextAreaElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    dom.window.HTMLTextAreaElement.prototype,
    "value",
  )!.set!;
  await React.act(async () => {
    setter.call(area, value);
    area.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

void test("the pane opens by itself on the draft's first change, on that change", async () => {
  const ide = await mount(
    <AgenticIde
      chat={<div />}
      texts={{ "a.py": "x = 1\n" }}
      repo={null}
      busy={false}
      onWrite={noop}
    />,
  );
  const pane = ide.container.querySelector<HTMLElement>('section[aria-label="Pane"]')!;
  assert.equal(pane.hasAttribute("inert"), false, "the pane is open");
  assert.ok(header(pane, "a.py"), "the change shows its diff");
  await ide.unmount();
});

void test("the user's keys hide, show and widen the panel, and open and close a tab in it", async () => {
  const open = { type: "identifier", name: "rightPanelOpen" } as const;
  setKeyRules([
    { command: "rightPanel.toggle", key: "mod+alt+b" },
    { command: "rightPanel.toggleMaximized", key: "mod+alt+e" },
    { command: "rightPanel.new", key: "mod+t", condition: open },
    { command: "rightPanel.close", key: "mod+w" },
  ]);
  const ide = await mount(
    <AgenticIde
      chat={<div />}
      texts={{ "a.py": "x = 1\n" }}
      repo={null}
      busy={false}
      onWrite={noop}
    />,
  );
  const pane = ide.container.querySelector<HTMLElement>('section[aria-label="Pane"]')!;
  const hidden = () => pane.hasAttribute("inert");
  const divider = () => ide.container.querySelector('[role="separator"][aria-valuenow]') !== null;
  const tabs = () => pane.querySelectorAll("[data-chip]").length;
  /** Press a key. True: the page took it. */
  const press = async (letter: string, more: KeyboardEventInit = {}) => {
    const event = new dom.window.KeyboardEvent("keydown", {
      key: letter,
      code: `Key${letter.toUpperCase()}`,
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
      ...more,
    });
    await React.act(async () => void document.body.dispatchEvent(event));
    return event.defaultPrevented;
  };
  try {
    assert.equal(hidden(), false);
    assert.equal(divider(), true);
    assert.equal(await press("e", { altKey: true }), true);
    // The full view starts when the chat column has eased shut.
    const column = ide.container.querySelector('section[aria-label="Chat"]')!;
    await React.act(async () => {
      column.dispatchEvent(new dom.window.Event("transitionend", { bubbles: true }));
    });
    assert.equal(divider(), false, "the panel takes the full width");
    assert.equal(await press("e", { altKey: true }), true);
    assert.equal(divider(), true);
    const before = tabs();
    assert.equal(await press("t"), true);
    assert.equal(tabs(), before + 1);
    assert.equal(await press("w"), true);
    assert.equal(tabs(), before);
    assert.equal(await press("b", { altKey: true }), true);
    assert.equal(hidden(), true);
    assert.equal(await press("b", { altKey: true, repeat: true }), true);
    assert.equal(hidden(), true, "a held key does not flicker");
    assert.equal(await press("t"), false, "a closed panel gets no new tab");
    assert.equal(await press("w"), false);
    assert.equal(await press("e", { altKey: true }), false);
    assert.equal(await press("b", { altKey: true }), true);
    assert.equal(hidden(), false);
  } finally {
    setKeyRules(null);
    await ide.unmount();
  }
});

void test("each saved chat keeps its own pane state, and a chat seen first starts closed", async () => {
  function Chat({ id }: { id: string }) {
    const report = useGeneralistPanelStateOptional()?.reportChats;
    React.useEffect(() => report?.(id, new Set(), new Set()), [report, id]);
    return null;
  }
  // The chat page mounts the IDE after the panel reports the chat.
  const at = (id: string, texts: Record<string, string> | null, busy = false) => (
    <GeneralistPanelProvider>
      <Chat id={id} />
      {texts && (
        <AgenticIde chat={<div />} texts={texts} repo={null} busy={busy} onWrite={noop} />
      )}
    </GeneralistPanelProvider>
  );
  const open = (root: ParentNode) =>
    !root.querySelector<HTMLElement>('section[aria-label="Pane"]')!.hasAttribute("inert");
  const draft = { "a.py": "x = 1\n" };
  const ide = await mount(at("hosted:pane-a", null));
  await ide.render(at("hosted:pane-a", draft));
  assert.equal(open(ide.container), false, "a draft that already had changes does not open the pane");
  await ide.render(at("hosted:pane-a", draft, true));
  await ide.render(at("hosted:pane-a", { ...draft, "b.py": "y = 2\n" }));
  assert.equal(open(ide.container), true, "the agent's turn opens the pane");
  await ide.render(at("hosted:pane-b", draft));
  assert.equal(open(ide.container), false, "another chat starts closed");
  await ide.render(at("hosted:pane-a", draft));
  assert.equal(open(ide.container), true, "the first chat keeps its open pane");
  await ide.unmount();
});

void test("the user's keys show, widen and hide the side pane", async () => {
  const ide = await mount(
    <AgenticIde chat={<div />} texts={{ "a.py": "x = 1\n" }} repo={null} busy={false} onWrite={noop} />,
  );
  const pane = () => ide.container.querySelector<HTMLElement>('section[aria-label="Pane"]')!;
  const press = async (key: string) => {
    const event = new dom.window.KeyboardEvent("keydown", {
      key,
      code: `Key${key.toUpperCase()}`,
      altKey: true,
      bubbles: true,
      cancelable: true,
    });
    await React.act(async () => void document.body.dispatchEvent(event));
    return event.defaultPrevented;
  };
  try {
    assert.equal(await press("b"), false, "no rule, no key");
    assert.equal(pane().hasAttribute("inert"), false);
    setKeyRules([
      { command: "rightPanel.toggle", key: "alt+b" },
      { command: "rightPanel.toggleMaximized", key: "alt+e" },
    ]);
    assert.equal(await press("e"), true);
    const column = ide.container.querySelector<HTMLElement>('section[aria-label="Chat"]')!;
    assert.equal(column.style.width, "0%", "the chat makes room for the full view");
    await React.act(async () => {
      column.dispatchEvent(new dom.window.Event("transitionend", { bubbles: true }));
    });
    assert.equal(byLabel(ide.container, "Exit full view").length, 1);
    await press("e");
    assert.equal(byLabel(ide.container, "Exit full view").length, 0);
    assert.equal(await press("b"), true);
    assert.equal(pane().hasAttribute("inert"), true);
    assert.equal(await press("e"), false, "a hidden pane has no full view");
    await press("b");
    assert.equal(pane().hasAttribute("inert"), false);
  } finally {
    setKeyRules(null);
    await ide.unmount();
  }
});

// The phone and desktop shells differ, so a resize across 768 px mounts the page again.
let phoneNow = false;
const mediaListeners = new Set<() => void>();
dom.window.matchMedia = ((query: string) => ({
  get matches() {
    return phoneNow && !query.includes("reduced-motion");
  },
  // The motion library keeps one reduced-motion listener for the whole page, so it is no sign of a mounted shell.
  addEventListener: (_: string, listener: () => void) =>
    query.includes("reduced-motion") || mediaListeners.add(listener),
  removeEventListener: (_: string, listener: () => void) => mediaListeners.delete(listener),
})) as never;
const flipDevice = () => {
  phoneNow = !phoneNow;
  for (const listener of [...mediaListeners]) listener();
};

function SavedChat({ id }: { id: string }) {
  const report = useGeneralistPanelStateOptional()?.reportChats;
  React.useEffect(() => report?.(id, new Set(), new Set()), [report, id]);
  return null;
}

// The chat header's Changes button, as the agent panel reads it.
let changesToggle: { open: boolean; toggle: () => void } | null = null;
function ToggleProbe() {
  changesToggle = useWizardStateOptional()?.changesToggle ?? null;
  return null;
}

function ShellPage({ account, chat, empty }: { account: string; chat?: string; empty?: boolean }) {
  const tree = (
    <WizardStateProvider>
      <GeneralistPanelProvider>
        {chat && <SavedChat id={chat} />}
        <ToggleProbe />
        <AgenticIde
          chat={<div />}
          texts={empty ? {} : { "a.py": "x = 1\n" }}
          repo={null}
          busy={false}
          onWrite={noop}
          account={account}
        />
      </GeneralistPanelProvider>
    </WizardStateProvider>
  );
  return useIsPhone() ? (
    <div data-shell="phone">{tree}</div>
  ) : (
    <main data-shell="desktop">{tree}</main>
  );
}

const shellPage = (props: {
  account: string;
  chat?: string;
  mountKey?: string;
  empty?: boolean;
}) => (
  <DeviceClassProvider initial="desktop">
    <ShellPage
      key={props.mountKey ?? "a"}
      account={props.account}
      chat={props.chat}
      empty={props.empty}
    />
  </DeviceClassProvider>
);
const chips = (root: ParentNode) =>
  [...root.querySelectorAll<HTMLElement>("[data-chip]")].map((c) => c.dataset.chip);
const activeChip = (root: ParentNode) =>
  root.querySelector('[data-chip] [aria-current="true"]')?.closest<HTMLElement>("[data-chip]")
    ?.dataset.chip;
const paneIsOpen = (root: ParentNode) =>
  !root.querySelector<HTMLElement>('section[aria-label="Pane"]')!.hasAttribute("inert");

/** Mount a new chat on the desktop shell, with the Tasks tab open and selected. */
async function newChatWithTasks(account = "acct-a") {
  phoneNow = false;
  const page = await mount(shellPage({ account }));
  assert.deepEqual(chips(page.container), ["changes"], "the first change opens the Changes tab");
  await click(byLabel(page.container, "New tab")[0]!);
  const tasks = [...page.container.querySelectorAll<HTMLElement>("[data-new-tab] button")].find(
    (b) => b.textContent?.includes("Tasks"),
  )!;
  await click(tasks);
  assert.deepEqual(chips(page.container), ["changes", "tasks"]);
  return page;
}

async function done(page: Awaited<ReturnType<typeof mount>>) {
  await page.unmount();
  phoneNow = false;
  assert.equal(mediaListeners.size, 0, "no shell stays mounted");
}

void test("a new chat keeps its pane over a resize between the phone and desktop shells", async () => {
  const page = await newChatWithTasks();
  await React.act(async () => flipDevice());
  assert.ok(page.container.querySelector('[data-shell="phone"]'), "the phone shell shows");
  assert.deepEqual(chips(page.container), ["changes", "tasks"], "the swap keeps the tabs");
  assert.equal(activeChip(page.container), "tasks", "the swap keeps the selected tab");
  assert.equal(paneIsOpen(page.container), true, "the swap keeps the pane open");
  await React.act(async () => flipDevice());
  assert.ok(page.container.querySelector('[data-shell="desktop"]'), "the desktop shell shows");
  assert.deepEqual(chips(page.container), ["changes", "tasks"], "a second swap keeps the tabs");
  assert.equal(activeChip(page.container), "tasks");
  await done(page);
});

void test("a pane opened by hand on a new chat with no changes stays open over a resize", async () => {
  phoneNow = false;
  const page = await mount(shellPage({ account: "acct-a", empty: true }));
  assert.equal(paneIsOpen(page.container), false, "no change opens the pane by itself");
  await React.act(async () => changesToggle!.toggle());
  assert.equal(paneIsOpen(page.container), true, "the header button opens the pane");
  await React.act(async () => flipDevice());
  await React.act(async () => flipDevice());
  assert.ok(page.container.querySelector('[data-shell="desktop"]'), "the desktop shell shows");
  assert.equal(paneIsOpen(page.container), true, "the swaps keep the pane open");
  await done(page);
});

void test("the motion time of Settings: 0 closes the pane at once, any other time fades it first", async () => {
  phoneNow = false;
  const page = await mount(shellPage({ account: "acct-a" }));
  const pane = () => page.container.querySelector('section[aria-label="Pane"] > div')!;
  try {
    await React.act(async () => changesToggle!.toggle());
    assert.equal(paneIsOpen(page.container), false);
    assert.equal(pane().classList.contains("hidden"), false, "the pane still fades");
    await React.act(async () => changesToggle!.toggle());
    await React.act(async () => setDevicePrefs({ panelMotion: 0 }));
    await React.act(async () => changesToggle!.toggle());
    assert.equal(pane().classList.contains("hidden"), true, "the pane is gone at once");
  } finally {
    await React.act(async () => setDevicePrefs({ panelMotion: DEFAULT_DEVICE_PREFS.panelMotion }));
  }
  await done(page);
});

void test("a new chat started on purpose starts clean, also its auto-open", async () => {
  const page = await newChatWithTasks();
  await page.render(shellPage({ account: "acct-a", mountKey: "b" }));
  assert.deepEqual(chips(page.container), ["changes"], "the new chat has only its Changes tab");
  assert.equal(activeChip(page.container), "changes", "the auto-open selects Changes again");
  assert.equal(paneIsOpen(page.container), true, "the auto-open opens the pane again");
  await done(page);
});

void test("a fresh visit after a resize starts clean", async () => {
  const first = await newChatWithTasks();
  await first.unmount();
  phoneNow = true;
  const again = await mount(shellPage({ account: "acct-a" }));
  assert.deepEqual(chips(again.container), ["changes"]);
  await done(again);
});

void test("a new chat's pane never moves to another account", async () => {
  const page = await newChatWithTasks("acct-a");
  await React.act(async () => {
    flipDevice();
    void page.render(shellPage({ account: "acct-b", mountKey: "b" }));
  });
  assert.ok(page.container.querySelector('[data-shell="phone"]'));
  assert.deepEqual(chips(page.container), ["changes"], "account B starts clean");
  await done(page);
});

void test("a saved chat that renders first with no key never shows a new chat's tabs", async () => {
  const page = await newChatWithTasks();
  // The saved chat mounts its own panel, so its first render has no chat key yet.
  await page.render(shellPage({ account: "acct-a", chat: "hosted:saved-x", mountKey: "b" }));
  assert.ok(!chips(page.container).includes("tasks"), "the saved chat has no Tasks tab");
  await React.act(async () => flipDevice());
  assert.ok(!chips(page.container).includes("tasks"), "the saved chat's swap shows no Tasks tab");
  await done(page);
});

void test("an edit in a file tab writes the file's new text", async () => {
  const edits: Array<[string, string]> = [];
  const pane = await mount(<ReviewPane {...props({ onEdit: (p, t) => edits.push([p, t]) })} />);
  await openInTab(pane.container, "src/a.py");
  const view = editorView(pane.container);
  assert.equal(view.state.doc.toString(), "x = 1\ny = 3\n");
  await React.act(async () => {
    view.dispatch({ changes: { from: 0, insert: "# note\n" }, userEvent: "input.type" });
  });
  assert.deepEqual(edits, [["src/a.py", "# note\nx = 1\ny = 3\n"]]);
  await pane.unmount();
});

void test("a re-render with a new edit handler keeps the editor's configuration", async () => {
  const edits: string[] = [];
  const pane = await mount(<ReviewPane {...props({ onEdit: () => edits.push("first") })} />);
  await openInTab(pane.container, "src/a.py");
  const view = editorView(pane.container);
  const state = view.state;
  await pane.render(<ReviewPane {...props({ onEdit: () => edits.push("second") })} />);
  // A reconfigure dispatches a transaction, which gives the view a new state.
  assert.equal(view.state, state);
  await React.act(async () => {
    view.dispatch({ changes: { from: 0, insert: "#\n" }, userEvent: "input.type" });
  });
  assert.deepEqual(edits, ["second"]);
  await pane.unmount();
});

const gutter = (root: ParentNode) =>
  [...root.querySelectorAll("span.tabular-nums")].map((el) => el.firstChild?.textContent);
const foldLabel = (root: ParentNode) =>
  [...root.querySelectorAll("button")].map((b) => b.textContent).find((t) => t?.includes("unmodified"));
const LONG = `${Array.from({ length: 30 }, (_, i) => `line ${i + 1}`).join("\n")}\n`;

void test("the split diff numbers its left side in the old file", async () => {
  const file = { path: "a.txt", before: "a\nb\nc\n", after: "b\nc\n" };
  const view = await mount(<DiffView file={file} mode="split" />);
  // Rows: a removed (old 1, empty right), b (old 2, new 1), c (old 3, new 2).
  assert.deepEqual(gutter(view.container), ["1", "2", "1", "3", "2"]);
  await view.unmount();
});

void test("a fold closes again when the diff options change", async () => {
  const file = { path: "a.txt", before: LONG, after: `${LONG}added\n` };
  const view = await mount(<DiffView file={file} />);
  assert.equal(foldLabel(view.container), "27 unmodified lines");
  const bar = [...view.container.querySelectorAll("button")].find((b) => b.textContent === "27 unmodified lines")!;
  await click(bar);
  assert.equal(foldLabel(view.container), "7 unmodified lines");
  await view.render(<DiffView file={file} ignoreSpace />);
  assert.equal(foldLabel(view.container), "27 unmodified lines");
  await view.unmount();
});

void test("a fold with a comment in it stays open", async () => {
  const file = { path: "a.txt", before: LONG, after: `${LONG}added\n` };
  const comments = [{ id: "c1", path: "a.txt", line: 5, text: "Look here" }];
  const view = await mount(
    <SessionProvider session={{ user: { name: "Test User" }, expires: "2099-01-01" }} refetchOnWindowFocus={false}>
      <DiffView file={file} comments={comments} />
    </SessionProvider>,
  );
  assert.equal(foldLabel(view.container), undefined);
  assert.ok(view.container.textContent?.includes("Look here"));
  await view.unmount();
});

void test("hide imports keeps a changed import line with a comment", async () => {
  const file = { path: "a.py", before: "x = 1\n", after: "import os\nimport re\nx = 1\n" };
  const comments = [{ id: "c1", path: "a.py", line: 2, text: "Why re" }];
  const view = await mount(
    <SessionProvider session={{ user: { name: "Test User" }, expires: "2099-01-01" }} refetchOnWindowFocus={false}>
      <DiffView file={file} comments={comments} hideImports />
    </SessionProvider>,
  );
  const text = view.container.textContent ?? "";
  assert.ok(!text.includes("import os"));
  assert.ok(text.includes("import re"));
  assert.ok(text.includes("Why re"));
  await view.unmount();
});

void test("a busy agent makes the editor read-only", async () => {
  const pane = await mount(<ReviewPane {...props({ readOnly: true })} />);
  await openInTab(pane.container, "src/a.py");
  const view = editorView(pane.container);
  assert.equal(view.state.readOnly, true);
  assert.equal(
    pane.container.querySelector(".cm-content")!.getAttribute("contenteditable"),
    "false",
  );
  await pane.unmount();
});

void test("a comment on a line can be added and deleted", async () => {
  let state: ReturnType<typeof useWizardStateOptional>;
  function Probe() {
    state = useWizardStateOptional();
    return null;
  }
  const ide = await mount(
    // A comment shows its author, from the session.
    <SessionProvider
      session={{ user: { name: "Test User" }, expires: "2099-01-01" }}
      refetchOnWindowFocus={false}
    >
      <WizardStateProvider>
        <AgenticIde
          chat={<div />}
          texts={{ "a.py": "x = 1\ny = 2\n" }}
          repo={null}
          busy={false}
          onWrite={noop}
        />
        <Probe />
      </WizardStateProvider>
    </SessionProvider>,
  );
  await click(byLabel(ide.container, "Comment on line 2")[0]!);
  await typeInto(ide.container.querySelector("textarea")!, "Rename y");
  await click(byLabel(ide.container, "Add comment")[0]!);
  assert.deepEqual(
    state!.lineComments.map(({ path, line, text }) => ({ path, line, text })),
    [{ path: "a.py", line: 2, text: "Rename y" }],
  );
  assert.ok(ide.container.textContent?.includes("Rename y"), "the comment shows under its line");
  const id = lineCommentId(state!.lineComments[0]!);

  await click(byLabel(ide.container, "Edit comment")[0]!);
  await typeInto(ide.container.querySelector("textarea")!, "Rename y to total");
  await click(byLabel(ide.container, "Save")[0]!);
  assert.deepEqual(
    state!.lineComments.map((c) => ({ id: lineCommentId(c), text: c.text })),
    [{ id, text: "Rename y to total" }],
    "an edit keeps the comment's id",
  );

  await click(byLabel(ide.container, "Delete comment")[0]!);
  assert.deepEqual(state!.lineComments, []);
  assert.equal(ide.container.textContent?.includes("Rename y"), false);
  await ide.unmount();
});

void test("a focus request opens that file", async () => {
  const opened: string[] = [];
  const base = props({ onOpenFile: (path) => opened.push(path) });
  const pane = await mount(<ReviewPane {...base} />);
  const row = () => pane.container.querySelector<HTMLElement>('aside button[title="src/b.py"]')!;
  assert.equal(row().getAttribute("aria-current"), null);

  // A changed file shows as the current diff.
  await pane.render(<ReviewPane {...base} request={{ path: "src/b.py", paths: ["src/b.py"] }} />);
  assert.equal(row().getAttribute("aria-current"), "true");

  // An unchanged file has no diff, so it opens in its editor.
  await pane.render(<ReviewPane {...base} request={{ path: "README.md" }} />);
  assert.equal(header(pane.container, "src/a.py"), null, "the diff list gives way to the file");
  assert.ok(pane.container.textContent?.includes("Hi"));
  assert.deepEqual(opened, ["README.md"]);
  await pane.unmount();
});

// A comment opened from the chat waits for its fold to mount, over a few frames.
const frames = () => React.act(() => new Promise<void>((done) => setTimeout(done, 100)));

// A comment card shows its author, from the session.
const Session = ({ children }: { children: React.ReactNode }) => (
  <SessionProvider
    session={{ user: { name: "Test User" }, expires: "2099-01-01" }}
    refetchOnWindowFocus={false}
  >
    {children}
  </SessionProvider>
);

async function scrolledTo(run: () => Promise<unknown>) {
  const seen: string[] = [];
  const proto = dom.window.HTMLElement.prototype;
  const original = proto.scrollIntoView;
  proto.scrollIntoView = function (this: HTMLElement) {
    if (this.dataset.commentId) seen.push(this.dataset.commentId);
  };
  try {
    await run();
    await frames();
  } finally {
    proto.scrollIntoView = original;
  }
  return seen;
}

void test("a request with a comment scrolls the diff to that comment", async () => {
  const comments = [
    { id: "c-one", path: "src/a.py", line: 1, text: "First" },
    { id: "c-two", path: "src/a.py", line: 2, text: "Second" },
  ];
  const base = props({ comments });
  const pane = await mount(
    <Session>
      <ReviewPane {...base} />
    </Session>,
  );
  const seen = await scrolledTo(() =>
    pane.render(
      <Session>
        <ReviewPane {...base} request={{ path: "src/a.py", comment: "c-two" }} />
      </Session>,
    ),
  );
  assert.deepEqual(seen, ["c-two"]);
  // A request without a comment scrolls to the file only.
  const none = await scrolledTo(() =>
    pane.render(
      <Session>
        <ReviewPane {...base} request={{ path: "src/a.py" }} />
      </Session>,
    ),
  );
  assert.deepEqual(none, []);
  await pane.unmount();
});

void test("a queued comment opens the pane at its line", async () => {
  let state: ReturnType<typeof useWizardStateOptional>;
  function Probe() {
    state = useWizardStateOptional();
    return null;
  }
  const ide = await mount(
    <Session>
      <WizardStateProvider>
        <AgenticIde
          chat={<div />}
          texts={{ "a.py": "x = 1\ny = 2\n" }}
          repo={null}
          busy={false}
          onWrite={noop}
        />
        <Probe />
      </WizardStateProvider>
    </Session>,
  );
  await React.act(async () => state!.addLineComment({ path: "a.py", line: 2, text: "Rename y" }));
  const id = lineCommentId(state!.lineComments[0]!);
  const seen = await scrolledTo(() =>
    React.act(async () => state!.viewChanges!("a.py", undefined, id)),
  );
  assert.deepEqual(seen, [id]);
  await ide.unmount();
});

void test("ten comments on a file match its lines once, and only when that file changes", async (t) => {
  let state: ReturnType<typeof useWizardStateOptional>;
  function Probe() {
    state = useWizardStateOptional();
    return null;
  }
  const chat = (data: string, other: string) => (
    <Session>
      <WizardStateProvider>
        <AgenticIde
          chat={<div />}
          texts={{ "d.json": data, "z.py": other }}
          repo={null}
          busy={false}
          onWrite={noop}
        />
        <Probe />
      </WizardStateProvider>
    </Session>
  );
  const on = Array.from({ length: 12 }, (_, i) => `counted line ${i}`).join("\n");
  const ide = await mount(chat(`start\n${on}\nend`, "x"));
  // Only a line map reads the text the user commented on, and it splits it once.
  const split = String.prototype.split;
  let maps = 0;
  t.mock.method(String.prototype, "split", function (this: string, ...args: [string]) {
    if (String(this) === on) maps++;
    return Reflect.apply(split, this, args) as string[];
  });
  const mapsFor = async (change: () => Promise<void>) => {
    maps = 0;
    await change();
    return maps;
  };
  assert.equal(await mapsFor(() => ide.render(chat(`start\n${on}\nend!`, "x"))), 0, "no comment");
  const add = async () =>
    React.act(async () => {
      for (let line = 1; line <= 10; line++)
        state!.addLineComment({ path: "d.json", line, text: "c", on });
    });
  assert.equal(await mapsFor(add), 1, "ten new comments");
  assert.equal(await mapsFor(() => ide.render(chat(`start\n${on}\nend!`, "xy"))), 0, "other file");
  assert.equal(await mapsFor(() => ide.render(chat(`new\nstart\n${on}\nend!`, "xy"))), 1, "its file");
  assert.deepEqual(
    state!.lineComments.map((c) => c.line),
    Array.from({ length: 10 }, (_, i) => i + 3),
  );
  await ide.unmount();
});

void test("a comment stays on its line when the file changes with no IDE on screen", async () => {
  let state: ReturnType<typeof useWizardStateOptional>;
  function Probe() {
    state = useWizardStateOptional();
    return null;
  }
  // A new key is a chat switch: the page mounts a new IDE for each chat.
  const chat = (
    key: string | null,
    text: string,
    more: { loading?: boolean; deleted?: string[] } = {},
  ) => (
    <Session>
      <WizardStateProvider>
        {key !== null && (
          <AgenticIde
            key={key}
            chat={<div />}
            texts={{ "a.py": text }}
            repo={null}
            busy={false}
            onWrite={noop}
            {...more}
          />
        )}
        <Probe />
      </WizardStateProvider>
    </Session>
  );
  const seen = () => state!.lineComments.map(({ line, lost }) => (lost ? "lost" : line));
  const view = await mount(chat("one", "x = 1\ny = 2\n"));
  await click(byLabel(view.container, "Comment on line 2")[0]!);
  await typeInto(view.container.querySelector("textarea")!, "Rename y");
  await click(byLabel(view.container, "Add comment")[0]!);
  assert.deepEqual(seen(), [2]);
  const id = lineCommentId(state!.lineComments[0]!);

  await view.render(chat("two", "a = 0\nx = 1\ny = 2\n"));
  assert.deepEqual(seen(), [3], "it moves with a line added while the chat was closed");
  await view.render(chat("two", "a = 0\nb = 0\nx = 1\ny = 2\n"));
  assert.deepEqual(seen(), [4], "it moves with a write on screen");
  await view.render(chat("two", "a = 0\nx = 1\nz = 3\n"));
  assert.deepEqual(seen(), ["lost"], "its line is gone");
  assert.equal(view.container.querySelector("[data-comment-id]"), null, "no other line shows it");
  await view.render(chat("three", "y = 2\n", { loading: true }));
  assert.deepEqual(seen(), ["lost"], "the chat's files are not here yet");
  await view.render(chat("three", "y = 2\n", { deleted: ["a.py"] }));
  assert.deepEqual(seen(), ["lost"], "the run deletes the file");
  await view.render(chat("three", "y = 2\n"));
  assert.deepEqual(seen(), [1], "a line that comes back is found again");
  assert.equal(lineCommentId(state!.lineComments[0]!), id, "it keeps its id");
  await view.render(chat(null, ""));
  assert.deepEqual(seen(), ["lost"], "with no IDE nothing knows the file");

  await React.act(async () => state!.updateLineComment(state!.lineComments[0]!, "Drop y"));
  assert.deepEqual(
    state!.lineComments.map((c) => c.text),
    ["Drop y"],
  );
  await React.act(async () => state!.removeLineComment(state!.lineComments[0]!));
  assert.equal(state!.lineComments.length, 0);
  await view.unmount();
});

void test("the chat floats only while the IDE docks it", async () => {
  let state: ReturnType<typeof useWizardStateOptional>;
  function Probe() {
    state = useWizardStateOptional();
    return null;
  }
  const ide = (chat: React.ReactNode) => (
    <Session>
      <WizardStateProvider>
        <AgenticIde
          chat={chat}
          texts={{ "a.py": "x = 1\n" }}
          repo={null}
          busy={false}
          onWrite={noop}
        />
        <Probe />
      </WizardStateProvider>
    </Session>
  );
  const view = await mount(ide(<div />));
  await click(byLabel(view.container, "Enter full view")[0]!);
  // The chat column eases shut first; the full view starts when its width ease ends.
  assert.equal(state!.chatFloat, null, "the chat stays docked while its column eases shut");
  const column = view.container.querySelector('section[aria-label="Chat"]')!;
  assert.equal((column as HTMLElement).style.width, "0%", "the column eases to no width");
  await React.act(async () => {
    column.dispatchEvent(new dom.window.Event("transitionend", { bubbles: true }));
  });
  assert.ok(state!.chatFloat, "the full view floats the docked chat");
  assert.equal((state! as ReturnType<typeof useWizardStateOptional>)?.chatFloat?.expanded, false, "the floating chat starts as the composer only");

  // The wizard left the step: it keeps the IDE mounted, and the chat docks elsewhere.
  await view.render(ide(null));
  assert.equal(state!.chatFloat, null, "another step shows the chat docked");

  await view.render(ide(<div />));
  assert.ok(state!.chatFloat, "back on the step, the full view floats the chat again");
  await view.unmount();
});

void test("the full view button shows only with a handler, and names its state", async () => {
  let presses = 0;
  const pane = await mount(<ReviewPane {...props()} />);
  assert.equal(byLabel(pane.container, "Enter full view").length, 0);

  await pane.render(<ReviewPane {...props({ full: false, onFull: () => presses++ })} />);
  await click(byLabel(pane.container, "Enter full view")[0]!);
  assert.equal(presses, 1);

  await pane.render(<ReviewPane {...props({ full: true, onFull: () => presses++ })} />);
  assert.equal(byLabel(pane.container, "Enter full view").length, 0);
  await click(byLabel(pane.container, "Exit full view")[0]!);
  assert.equal(presses, 2);
  await pane.unmount();
});

void test("a file's status reads the draft against the repository", () => {
  assert.equal(statusOf({ path: "a", before: "", after: "x\n" }), "added");
  assert.equal(statusOf({ path: "a", before: "x\n", after: "y\n" }), "modified");
  assert.equal(
    statusOf({ path: "a", before: "x", after: "x\n" }),
    "unchanged",
    "a final newline is no change",
  );
  assert.equal(
    statusOf({ path: "a", before: "x\n", after: "" }),
    "modified",
    "an emptied file is not deleted",
  );
  assert.equal(statusOf({ path: "a", before: "", after: "x\n", loading: true }), "modified");
  assert.equal(
    statusOf({ path: "a", before: "", after: "x\n", existed: true }),
    "modified",
    "an existing empty file is not added",
  );
});

void test("a folder the user opened stays open when a change lands in it", async () => {
  const quiet = { path: "src/a.py", before: "x\n", after: "x\n" };
  const view = await mount(<FileTree root={buildTree([quiet])} selected={null} onSelect={noop} />);
  const folder = () => view.container.querySelector("button[aria-expanded]")!;
  assert.equal(folder().getAttribute("aria-expanded"), "false");
  await click(folder());
  assert.equal(folder().getAttribute("aria-expanded"), "true");
  await view.render(
    <FileTree root={buildTree([{ ...quiet, after: "y\n" }])} selected={null} onSelect={noop} />,
  );
  assert.equal(folder().getAttribute("aria-expanded"), "true");
  await view.unmount();
});

void test("the same two texts give the same cached diff", () => {
  const first = diffLines("a\nb\n", "a\nc\n");
  assert.equal(diffLines("a\nb\n", "a\nc\n"), first);
  assert.notEqual(diffLines("a\nb\n", "a\nc\n", true), first, "ignoring space is its own entry");
  assert.deepEqual(
    first.map((l) => l.kind),
    ["same", "del", "add"],
  );
});

void test("a large diff shows one file at a time", async () => {
  const many: RepoFile[] = Array.from({ length: 130 }, (_, i) => ({
    path: `f${String(i).padStart(3, "0")}.py`,
    before: "",
    after: `n = ${i}\n`,
  }));
  const pane = await mount(<ReviewPane {...props({ files: many })} />);
  assert.ok(pane.container.textContent?.includes("Large diff. Showing one file at a time."));
  const shown = () =>
    [...pane.container.querySelectorAll("header[title]")].map((h) => h.getAttribute("title"));
  assert.deepEqual(shown(), ["f000.py"]);
  await click(byLabel(pane.container, "Next file")[0]!);
  assert.deepEqual(shown(), ["f001.py"]);
  await pane.unmount();
});

void test("Next and Previous change step through a file's changes and wrap", async () => {
  const file: RepoFile = { path: "s.py", before: "a\nb\nc\nd\ne\n", after: "A\nb\nc\nd\nE\n" };
  const pane = await mount(<ReviewPane {...props({ files: [file] })} />);
  await openInTab(pane.container, "s.py");
  const view = editorView(pane.container);
  const line = () => view.state.doc.lineAt(view.state.selection.main.head).number;
  const step = (label: string) => click(byLabel(pane.container, label)[0]!);
  assert.equal(line(), 1);
  await step("Next change");
  assert.equal(line(), 5);
  await step("Next change");
  assert.equal(line(), 1, "past the last change, Next wraps to the first");
  await step("Previous change");
  assert.equal(line(), 5);
  await pane.unmount();
});

// A file tab in the pane's strip names its file by its full path.
const paneTab = (root: ParentNode, path: string) =>
  [...root.querySelectorAll<HTMLElement>("button > span[title]")]
    .find((s) => s.title === path)
    ?.closest("button");
// A tree row carries the file's name; only the file list's rows carry its path as a title.
const treeRow = (root: ParentNode, name: string) =>
  [...root.querySelectorAll<HTMLElement>("aside button[style]")].find(
    (b) => b.textContent?.trim() === name,
  );
const flush = () =>
  React.act(async () => {
    for (let i = 0; i < 5; i++) await Promise.resolve();
  });

void test("a tree row opens its file as a preview pane tab, and the next replaces it", async () => {
  const repo = {
    folder: "repo",
    tree: Promise.resolve({ children: new Map(), files: new Set(["x.py", "y.py"]) }),
    read: () => Promise.resolve({ text: "z = 1\n" }),
  };
  const ide = await mount(
    <AgenticIde chat={<div />} texts={{ "a.py": "x = 1\n" }} repo={repo} busy={false} onWrite={noop} />,
  );
  await flush();
  await click(treeRow(ide.container, "x.py")!);
  await flush();
  assert.ok(paneTab(ide.container, "x.py")?.closest(".italic"), "the opened file is a preview");
  await click(treeRow(ide.container, "y.py")!);
  await flush();
  assert.equal(paneTab(ide.container, "x.py"), undefined, "the next preview replaces it");
  assert.ok(paneTab(ide.container, "y.py"));
  await ide.unmount();
});

void test("a diff header folds from its button, as the keyboard reaches it", async () => {
  const pane = await mount(<ReviewPane {...props()} />);
  const fold = () => header(pane.container, "src/a.py")!.querySelector("button[aria-expanded]")!;
  assert.equal(fold().getAttribute("aria-expanded"), "true");
  await click(fold());
  assert.equal(fold().getAttribute("aria-expanded"), "false");
  await click(fold());
  assert.equal(fold().getAttribute("aria-expanded"), "true");
  await pane.unmount();
});

void test("word wrap applies to the editor of a file tab", async () => {
  const pane = await mount(<ReviewPane {...props()} />);
  await openInTab(pane.container, "src/a.py");
  assert.ok(pane.container.querySelector(".cm-content.cm-lineWrapping"), "lines wrap by default");
  await pane.unmount();
});

void test("a failed read shows a notice, and opening the file again reads it again", async () => {
  let attempt = 0;
  let finish: (value: { text: string }) => void = noop;
  const repo = {
    folder: "repo",
    tree: Promise.resolve({ children: new Map(), files: new Set(["src/x.py"]) }),
    read: (path: string) => {
      if (path !== "src/x.py") return Promise.resolve({ issue: "missing" as const });
      attempt += 1;
      if (attempt === 1) return Promise.reject(new Error("network"));
      return new Promise<{ text: string }>((resolve) => (finish = resolve));
    },
  };
  const ide = await mount(
    <AgenticIde
      chat={<div />}
      texts={{ "a.py": "x = 1\n" }}
      repo={repo}
      busy={false}
      onWrite={noop}
    />,
  );
  await flush();
  const row = () => treeRow(ide.container, "x.py")!;
  await click(treeRow(ide.container, "src")!);
  await click(row());
  await flush();
  assert.equal(attempt, 1);
  assert.ok(ide.container.textContent?.includes("Skynet could not read this file"));

  await click(row());
  await flush();
  assert.equal(attempt, 2);
  assert.ok(ide.container.textContent?.includes("Loading the file"), "the retry shows as loading");
  assert.equal(ide.container.textContent?.includes("Skynet could not read this file"), false);

  await React.act(async () => finish({ text: "y = 2\n" }));
  await flush();
  assert.equal(editorView(ide.container).state.doc.toString(), "y = 2\n");
  await ide.unmount();
});

void test("a click on the tab of an unread file reads it again", async () => {
  let attempt = 0;
  let finish: (value: { text: string }) => void = noop;
  const repo = {
    folder: "repo",
    tree: Promise.resolve({ children: new Map(), files: new Set(["src/x.py"]) }),
    read: (path: string) => {
      if (path !== "src/x.py") return Promise.resolve({ issue: "missing" as const });
      attempt += 1;
      if (attempt === 1) return Promise.reject(new Error("network"));
      return new Promise<{ text: string }>((resolve) => (finish = resolve));
    },
  };
  const ide = await mount(
    <AgenticIde
      chat={<div />}
      texts={{ "a.py": "x = 1\n" }}
      repo={repo}
      busy={false}
      onWrite={noop}
    />,
  );
  await flush();
  const row = () => treeRow(ide.container, "x.py")!;
  await click(treeRow(ide.container, "src")!);
  await click(row());
  await flush();
  assert.equal(attempt, 1);
  assert.ok(ide.container.textContent?.includes("Skynet could not read this file"));

  await click(paneTab(ide.container, "src/x.py")!);
  await flush();
  assert.equal(attempt, 2);
  assert.ok(ide.container.textContent?.includes("Loading the file"), "the retry shows as loading");
  assert.equal(ide.container.textContent?.includes("Skynet could not read this file"), false);

  await React.act(async () => finish({ text: "y = 2\n" }));
  await flush();
  assert.equal(editorView(ide.container).state.doc.toString(), "y = 2\n");
  await ide.unmount();
});

void test("a repository file named like an object key still lists and reads", async () => {
  const asked: string[] = [];
  const repo = {
    folder: "repo",
    tree: Promise.resolve({ children: new Map(), files: new Set(["toString"]) }),
    read: (path: string) => {
      asked.push(path);
      return Promise.resolve(path === "toString" ? { text: "k = 1\n" } : { issue: "missing" as const });
    },
  };
  const ide = await mount(
    <AgenticIde chat={<div />} texts={{ "a.py": "x = 1\n" }} repo={repo} busy={false} onWrite={noop} />,
  );
  await flush();
  await click(treeRow(ide.container, "toString")!);
  await flush();
  assert.ok(asked.includes("toString"));
  assert.equal(editorView(ide.container).state.doc.toString(), "k = 1\n");
  await ide.unmount();
});
