/*
 * Mounts the web chat's changes card in jsdom: the counts, the diff, the limits
 * and the comments on a line. workspace-changes-card.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { ChatChangedFile, ChatChanges } from "@/shared/lib/api";
import type { Answer } from "../lib/place-draft";

// The repository picker's skeleton imports a stylesheet, which Node cannot load.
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
  // The branch chip's tooltip measures its trigger; jsdom has no ResizeObserver.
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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { diffBlocks, diffLines } = await import("@/features/submit/agentic-ide/review/lib");
const { placeDraft, withOrigin } = await import("../lib/place-draft");
const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { WizardStateProvider, useWizardStateOptional } = await import("../hooks/use-wizard-state");
const { msg } = await import("@/shared/lib/messages");
const { noteEngineChat } = await import("@/features/local-engine/lib/chats");
const { WorkspaceChanges } = await import("./WorkspaceChangesCard");
const { joinLineComments, splitLineComments } = await import("@/shared/ui/agent/line-comments");

// jsdom has no layout, so it cannot scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};

after(() => dom.window.close());

const FILE: ChatChangedFile = {
  path: "src/app.py",
  old_path: null,
  change: "edited",
  added: 1,
  removed: 1,
  note: null,
  cut: false,
  hunks: [
    { old_start: 10, new_start: 12, lines: [" keep", "-old line", "+new line", " tail"] },
    { old_start: 90, new_start: 92, lines: ["+far line"] },
  ],
};
const changes = (over: Partial<ChatChanges> = {}): ChatChanges => ({
  repository: "acme/shop",
  folder: "repo",
  branch: "dev",
  commit: "a".repeat(40),
  file_count: 1,
  added: 2,
  removed: 1,
  uncounted: 0,
  max_files: 50,
  max_lines: 400,
  files: [FILE],
  ...over,
});

/** The file after a turn: the changed line moved down, or became another line. */
const movedFile = (newStart: number, line = "new line"): ChatChangedFile => ({
  ...FILE,
  hunks: [
    { old_start: 10, new_start: newStart, lines: [" keep", "-old line", `+${line}`, " tail"] },
    { old_start: 90, new_start: newStart + 80, lines: ["+far line"] },
  ],
});
const REVIEW: ChatChangedFile = {
  ...FILE,
  path: "lib/util.py",
  hunks: [{ old_start: 1, new_start: 1, lines: ["+pass", "+pass"] }],
};

/** An answer for the branch `main`: it compares the files with another commit. */
const changesMain = (over: Partial<ChatChanges> = {}) =>
  changes({ commit: "b".repeat(40), ...over });

/** Answer the changes route and the branch list, and keep the called addresses. */
function serve(answer: (against: string, repository: string) => [unknown, number?]) {
  const calls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "https://example.test");
    const isChanges = url.pathname.endsWith("/changes");
    if (isChanges) calls.push(url.pathname.replace(/^.*\/agent/, "/agent") + url.search);
    const [value, status] = isChanges
      ? answer(url.searchParams.get("against") ?? "", url.searchParams.get("repository") ?? "")
      : [{ branches: ["main", "dev"], default_branch: "main" }];
    return new Response(JSON.stringify(value), {
      status: status ?? 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return calls;
}

let wizard: ReturnType<typeof useWizardStateOptional> = null;
function Probe() {
  wizard = useWizardStateOptional();
  return null;
}

const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 30)));

async function mount() {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const render = async (
    props: { chatId?: string; busy?: boolean; extras?: string[]; local?: boolean } | null,
  ) => {
    React.act(() =>
      root.render(
        <SessionProvider session={null}>
          <WizardStateProvider>
            <Probe />
            {props && (
              <WorkspaceChanges
                key={props.chatId ?? "chat-1"}
                chatId={props.chatId ?? "chat-1"}
                repositories={["acme/shop", ...(props.extras ?? [])].map((repository) => ({
                  repository,
                  branch: null,
                }))}
                busy={!!props.busy}
                local={props.local}
              />
            )}
          </WizardStateProvider>
        </SessionProvider>,
      ),
    );
    await settle();
  };
  const unmount = () => {
    React.act(() => root.unmount());
    host.remove();
    mounted.delete(unmount);
  };
  mounted.add(unmount);
  return { host, render, unmount };
}

// A failed test leaves its view, which must not fail the next tests too.
const mounted = new Set<() => void>();
afterEach(() => mounted.forEach((unmount) => unmount()));

const card = () => document.querySelector<HTMLElement>("[data-testid=chat-changes-card]");
const dialog = () => document.querySelector<HTMLElement>("[role=dialog]");
const click = async (el: Element | null | undefined) => {
  assert.ok(el);
  React.act(() => (el as HTMLElement).click());
  await settle();
};
const button = (root: ParentNode | null, name: string) =>
  [...(root?.querySelectorAll<HTMLElement>("button") ?? [])].find(
    (el) => el.textContent?.trim() === name || el.getAttribute("aria-label")?.startsWith(name),
  );

/** Answer like `serve`, but keep an answer back while its branch is on hold. It ignores the abort. */
function serveHeld(answer: (against: string) => ChatChanges) {
  serve((against) => [answer(against)]);
  const plain = globalThis.fetch;
  const holds = new Map<string, Promise<void>>();
  const opens = new Map<string, () => void>();
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "https://example.test");
    const response = await plain(input);
    if (url.pathname.endsWith("/changes")) await holds.get(url.searchParams.get("against") ?? "");
    return response;
  }) as typeof fetch;
  return {
    hold: (branch: string) =>
      holds.set(branch, new Promise((done) => opens.set(branch, () => done()))),
    release: async (branch: string) => {
      opens.get(branch)?.();
      await settle();
    },
  };
}

const total = () => dialog()?.querySelector("[data-testid=chat-changes-total]")?.textContent;

/** Compare the open dialog with the branch `main`. */
async function pickMain() {
  await click(button(dialog(), "Compare with"));
  await click(
    [...document.querySelectorAll<HTMLElement>("button,[role=option],[role=menuitemradio]")].find(
      (el) => el.textContent?.trim() === "main",
    ),
  );
}

/** Compare the open dialog with the chat's own branch again. */
async function pickOwn() {
  await click(button(dialog(), "Compare with"));
  await click(
    [...document.querySelectorAll<HTMLElement>("button,[role=option],[role=menuitemradio]")].find(
      (el) => el.textContent?.trim() === "dev",
    ),
  );
}

async function closeDialog() {
  await click(button(dialog(), "Close"));
  assert.equal(dialog(), null);
}

/** Type words in the comment box that is open. */
function typeWords(text: string) {
  const area = dialog()?.querySelector("textarea");
  assert.ok(area);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value")?.set?.call(
      area,
      text,
    );
    area.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

/** Press a key in the comment box that is open: Enter saves the words, Escape closes an empty box. */
async function press(key: "Enter" | "Escape", from = "textarea") {
  const area = dialog()?.querySelector(from);
  assert.ok(area);
  React.act(() => {
    area.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", {
        key,
        metaKey: key === "Enter",
        bubbles: true,
        cancelable: true,
      }),
    );
  });
  await settle();
}

/** Write a comment on a line of the open diff. */
async function comment(text: string, line = 13) {
  await click(button(dialog(), `Comment on line ${line}`));
  typeWords(text);
  await press("Enter");
}

void test("the card counts the changes, and reads them again only when a turn ends", async () => {
  const calls = serve(() => [changes()]);
  const view = await mount();
  await view.render({ busy: true });
  assert.equal(calls.length, 0);
  assert.equal(card(), null);
  await view.render({ busy: false });
  assert.deepEqual(calls, ["/agent/conversations/chat-1/changes?repository=acme%2Fshop"]);
  assert.match(card()?.textContent ?? "", /Changed files: 1/);
  await view.render({ busy: true });
  assert.equal(calls.length, 1);
  await view.render({ busy: false });
  assert.equal(calls.length, 2);
  view.unmount();
});

void test("a chat with no changes shows no card", async () => {
  serve(() => [changes({ file_count: 0, files: [] })]);
  const view = await mount();
  await view.render({});
  assert.equal(card(), null);
  view.unmount();
});

void test("the diff shows the server's line numbers, and code stays left to right in Hebrew", async () => {
  document.documentElement.dir = "rtl";
  serve(() => [changes()]);
  const view = await mount();
  await view.render({});
  await click(card());
  const code = [...(dialog()?.querySelectorAll<HTMLElement>(".ide-code") ?? [])];
  assert.equal(code.length, 2);
  for (const part of code) assert.equal(part.getAttribute("dir"), "ltr");
  assert.match(code[0]?.textContent ?? "", /old line[\s\S]*new line/);
  assert.match(code[0]?.textContent ?? "", /13/);
  assert.match(code[1]?.textContent ?? "", /92/);
  const name = dialog()?.querySelector<HTMLElement>("[data-changed-file] bdi");
  assert.equal(name?.getAttribute("dir"), "ltr");
  assert.equal(name?.title, "src/app.py");
  document.documentElement.dir = "";
  view.unmount();
});

void test("the view names everything that it leaves out", async () => {
  const bare = { added: null, removed: null, hunks: [] };
  const files: ChatChangedFile[] = [
    { ...FILE, cut: true },
    { ...FILE, ...bare, path: "big.txt", note: "too_large" },
    { ...FILE, ...bare, path: "logo.png", note: "binary" },
    { ...FILE, ...bare, path: "to", note: "link" },
    { ...FILE, ...bare, path: "run.sh", note: "mode" },
    { ...FILE, path: "new.py", old_path: "old.py", change: "renamed" },
  ];
  serve(() => [changes({ files, file_count: 60, uncounted: 1 })]);
  const view = await mount();
  await view.render({});
  await click(card());
  const text = dialog()?.textContent ?? "";
  assert.match(text, /Only the first 6 of 60 changed files are shown/);
  assert.match(text, /not in the line totals: 1/);
  assert.match(text, /This file has more changed lines/);
  assert.match(text, /Old name: old\.py/);
  assert.match(text, /This is a link/);
  assert.match(text, /Only the file's permissions changed/);
  view.unmount();
});

void test("a comment on a line reaches the next message with its file and line", async () => {
  let file = FILE;
  serve(() => [changes({ files: [file] })]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Use a constant");
  const list = wizard?.lineComments ?? [];
  assert.equal(list.length, 1);
  assert.equal(list[0]?.path, "src/app.py");
  assert.equal(list[0]?.text, "Use a constant");
  assert.equal(list[0]?.quote, "new line");
  const line = list[0]?.line;
  assert.ok(line);
  const sent = joinLineComments("Please fix", [...list]);
  assert.match(sent, new RegExp(`path="src/app\\.py" line="${line}"`));
  assert.equal(splitLineComments(sent).comments.length, 1);

  // The next chat must not get this chat's comments, and this chat keeps them.
  const goTo = async (chatId: string) => {
    React.act(() => wizard?.setLineCommentsDraft(chatId));
    await view.render({ chatId });
  };
  React.act(() => wizard?.clearLineComments());
  await goTo("chat-1");
  await comment("Use a constant");
  await goTo("chat-2");
  assert.equal(wizard?.lineComments.length, 0);
  // A turn moved the line while the chat was off screen.
  file = movedFile(17);
  await goTo("chat-1");
  assert.deepEqual(
    wizard?.lineComments.map((c) => [c.line, c.text, !!c.changed]),
    [[18, "Use a constant", false]],
  );
  // A turn replaced the line while the chat was off screen.
  await goTo("chat-2");
  file = movedFile(17, "other line");
  await goTo("chat-1");
  assert.deepEqual(
    wizard?.lineComments.map((c) => [c.line, !!c.changed]),
    [[18, true]],
  );
  view.unmount();
});

void test("a draft comment follows its line when a turn moves it, and says when the line changed", async () => {
  let file = FILE;
  serve(() => [changes({ files: [file] })]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Use a constant");
  const draft = () => {
    const [only] = wizard?.lineComments ?? [];
    return [only?.line, only?.text, !!only?.changed];
  };
  assert.deepEqual(draft(), [13, "Use a constant", false]);
  const turn = async (next: ChatChangedFile) => {
    file = next;
    await view.render({ busy: true });
    await view.render({ busy: false });
  };
  await turn(movedFile(17));
  assert.deepEqual(draft(), [18, "Use a constant", false]);
  assert.match(dialog()?.textContent ?? "", /Use a constant/);
  await turn(movedFile(17, "newer line"));
  assert.deepEqual(draft(), [18, "Use a constant", true]);
  view.unmount();
});

void test("a turn that does not touch the file, or another compare, does not mark a comment", async () => {
  let other = FILE;
  serve((against) => [
    against
      ? changesMain({ files: [movedFile(40, "main line")] })
      : changes({ files: [REVIEW, other] }),
  ]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Which one?", 1);
  const drafts = () => wizard?.lineComments.map((c) => [c.path, c.line, !!c.changed]);
  assert.deepEqual(drafts(), [["lib/util.py", 1, false]]);
  other = movedFile(17);
  await view.render({ busy: true });
  await view.render({ busy: false });
  assert.deepEqual(drafts(), [["lib/util.py", 1, false]]);
  await pickMain();
  assert.deepEqual(drafts(), [["lib/util.py", 1, false]]);
  view.unmount();
});

const places = () => wizard?.lineComments.map((c) => [c.line, !!c.changed]);

void test("a draft does not move to an equal line that was there before", async () => {
  const twice = (first: string): ChatChangedFile => ({
    ...FILE,
    hunks: [
      {
        old_start: 1,
        new_start: 1,
        lines: ["+def a():", `+${first}`, "+", "+def b():", "+  return None"],
      },
    ],
  });
  let file = twice("  return None");
  serve(() => [changes({ files: [file] })]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Return a number", 2);
  file = twice("  return 1");
  await view.render({ busy: true });
  await view.render({ busy: false });
  assert.deepEqual(places(), [[2, true]]);
  view.unmount();
});

void test("a draft does not move to an equal line while its chat is off screen", async () => {
  const two = (...first: string[]) => added(block(1, "def a():", ...first, "", "def b():", NONE));
  for (const [lines, now, after] of [
    [[2], two("  return 1"), [[2, true]]],
    [[2], two(), [[2, true]]],
    // One hunk holds both lines, so neither place is certain.
    [
      [2, 5],
      two("  return 1"),
      [
        [2, true],
        [5, true],
      ],
    ],
  ] as const) {
    let file = two(NONE);
    serve(() => [changes({ files: [file] })]);
    const view = await mount();
    const goTo = async (chatId: string) => {
      React.act(() => wizard?.setLineCommentsDraft(chatId));
      await view.render({ chatId });
    };
    await view.render({});
    await goTo("chat-1");
    await click(card());
    for (const line of lines) await comment("Return a number", line);
    await goTo("chat-2");
    file = now;
    await goTo("chat-1");
    assert.deepEqual(places(), after);
    view.unmount();
  }
});

void test("a draft gets a mark when another part of the file that the user saw changes", async () => {
  // The names tell which record is which, so a new name can mean that the first record left.
  const names = (second: string) =>
    added(
      { old_start: 1, new_start: 1, lines: [" {", "-  name: a", "   key: 1"] },
      { old_start: 9, new_start: 8, lines: ["   key: 1", `+  name: ${second}`, " }"] },
    );
  let file = names("b");
  serve(() => [changes({ files: [file] })]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Why?", 1);
  file = names("c");
  await view.render({ busy: true });
  await view.render({ busy: false });
  assert.deepEqual(places(), [[1, true]]);
  view.unmount();
});

void test("a failed read after a turn marks the draft until the next good one", async () => {
  let down = false;
  serve(() => (down ? [{ detail: "GitHub is down." }, 409] : [changes()]));
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Use a constant");
  down = true;
  await closeDialog();
  await click(card());
  assert.deepEqual(places(), [[13, false]]);
  await view.render({ busy: true });
  await view.render({ busy: false });
  assert.deepEqual(places(), [[13, true]]);
  down = false;
  await click(button(dialog(), "Try again"));
  assert.deepEqual(places(), [[13, false]]);
});

void test("a draft in a cut diff gets a mark after a turn, but not from another look", async () => {
  serve(() => [changes({ files: [{ ...FILE, cut: true }] })]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Use a constant");
  await closeDialog();
  await click(card());
  assert.deepEqual(places(), [[13, false]]);
  await view.render({ busy: true });
  await view.render({ busy: false });
  assert.deepEqual(places(), [[13, true]]);
});

void test("a draft follows its line when the new files come from another tab", async () => {
  let file = FILE;
  serve((against) => [
    against ? changesMain({ files: [movedFile(12)] }) : changes({ files: [file] }),
  ]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Use a constant");
  await closeDialog();
  file = movedFile(30);
  await click(card());
  assert.deepEqual(places(), [[31, false]]);

  // The same, while the user looks at a compare.
  await pickMain();
  file = movedFile(40);
  await pickOwn();
  assert.deepEqual(places(), [[41, false]]);
  view.unmount();
});

void test("a draft on the old diff after a closed compare follows its line", async () => {
  let file = FILE;
  const held = serveHeld((against) => (against ? changesMain : changes)({ files: [file] }));
  const view = await mount();
  await view.render({});
  await click(card());
  await pickMain();
  file = movedFile(30);
  await view.render({ busy: true });
  await view.render({ busy: false });
  held.hold("");
  await closeDialog();
  await click(card());
  await comment("Use a constant");
  assert.deepEqual(places(), [[13, false]]);
  await held.release("");
  assert.deepEqual(places(), [[31, false]]);
  view.unmount();
});

/** Added lines from line `start` on. */
const block = (start: number, ...lines: string[]) => ({
  old_start: start,
  new_start: start,
  lines: lines.map((line) => `+${line}`),
});
/** Added lines that stood from line `from` on, and now stand from line `to` on. */
const moved = (from: number, to: number, ...lines: string[]) => ({
  ...block(to, ...lines),
  old_start: from,
});
const NONE = "  return None";

/** Open the diff after one compare with `main`, and return how to change the files. */
async function afterCompare() {
  let own: ChatChangedFile = { ...FILE, hunks: [block(10, "def a():", NONE)] };
  let main: ChatChangedFile = { ...FILE, hunks: [block(30, "x = 1")] };
  let commit = "b".repeat(40);
  serve((against) => [
    against ? changesMain({ files: [main], commit }) : changes({ files: [own] }),
  ]);
  const view = await mount();
  await view.render({});
  await click(card());
  await pickMain();
  await pickOwn();
  const set = (files: { own?: ChatChangedFile; main?: ChatChangedFile; commit?: string }) => {
    commit = files.commit ?? commit;
    own = files.own ?? own;
    main = files.main ?? main;
  };
  const turn = async (files: Parameters<typeof set>[0]) => {
    set(files);
    await view.render({ busy: true });
    await view.render({ busy: false });
  };
  return { set, turn };
}

void test("a second compare does not move a newer draft to an equal line", async () => {
  const own = { ...FILE, hunks: [block(10, "def a():", NONE), block(60, "def b():", NONE)] };
  const main = { ...FILE, hunks: [block(30, "x = 1"), block(60, "def b():", NONE)] };
  const { turn } = await afterCompare();
  await turn({ own, main });
  await comment("Return a number", 11);
  await pickMain();
  assert.deepEqual(places(), [[11, false]]);
  await pickOwn();
  assert.deepEqual(places(), [[11, false]]);
});

void test("a draft stays without a mark when only the other branch moves", async () => {
  const { set } = await afterCompare();
  await comment("Return a number", 11);
  set({ main: { ...FILE, hunks: [block(40, "y = 1")] }, commit: "c".repeat(40) });
  await pickMain();
  assert.deepEqual(places(), [[11, false]]);
});

void test("a second compare that shows another text on the draft's line marks it", async () => {
  const { set } = await afterCompare();
  await comment("Return a number", 11);
  const now = { ...FILE, hunks: [block(1, "import os"), moved(10, 11, "def a():", NONE)] };
  set({ own: now, main: now });
  await pickMain();
  assert.deepEqual(places(), [[11, true]]);
  // The chat's own diff shows where the line went.
  await pickOwn();
  assert.deepEqual(places(), [[12, false]]);
});

const added = (...hunks: Array<ReturnType<typeof block>>): ChatChangedFile => ({ ...FILE, hunks });
/** The lines that the next message names, with the line text that goes with each. */
const sentLines = () =>
  splitLineComments(joinLineComments("Fix it", wizard?.lineComments ?? [])).comments.map((c) => [
    c.line,
    c.quote,
  ]);

void test("a compare that did not show a draft's line marks it, and the draft's own diff moves it", async () => {
  const at = (start: number) => added(moved(10, start, "def a():", NONE));
  const { set, turn } = await afterCompare();
  await comment("Return a number", 11);
  await pickMain();
  await turn({ own: at(30), main: at(30) });
  assert.deepEqual(places(), [[11, true]]);
  set({ own: at(50), main: at(50) });
  await pickOwn();
  assert.deepEqual(places(), [[51, false]]);
});

void test("a turn during a compare marks a draft only when the hunks of its file changed", async () => {
  const { turn } = await afterCompare();
  await comment("Return a number", 11);
  await pickMain();
  await turn({});
  assert.deepEqual(places(), [[11, false]]);
  await turn({
    own: added(moved(10, 30, "def a():", NONE)),
    main: added(block(50, "x = 1")),
  });
  assert.deepEqual(places(), [[11, true]]);
  await pickOwn();
  assert.deepEqual(places(), [[31, false]]);
});

void test("a turn during a compare does not move a draft to a new equal line", async () => {
  const { turn } = await afterCompare();
  await comment("Return a number", 11);
  await pickMain();
  const more = block(60, "def b():", NONE);
  await turn({
    own: added(block(10, "def a():", NONE), more),
    main: added(block(30, "x = 1"), more),
  });
  assert.deepEqual(places(), [[11, true]]);
  assert.deepEqual(sentLines(), [[11, NONE]]);
  // The new equal line can be the draft's own one, so only a diff without it takes the mark back.
  await pickOwn();
  assert.deepEqual(places(), [[11, true]]);
  await turn({ own: added(block(10, "def a():", NONE)) });
  assert.deepEqual(places(), [[11, false]]);
  assert.deepEqual(sentLines(), [[11, NONE]]);
});

void test("a draft gets a mark when a second change deletes its line", async () => {
  const at = (start: number) => added(moved(10, start, "def a():", NONE));
  // The compare shows the draft's line only after the turn, or also before it.
  for (const main of [added(block(30, "x = 1")), at(10)]) {
    const { set, turn } = await afterCompare();
    await turn({ main });
    await comment("Return a number", 11);
    await pickMain();
    await turn({ own: at(30), main: at(30) });
    assert.deepEqual(places(), [[11, true]]);
    set({ own: added(block(30, "def a():")) });
    await pickOwn();
    assert.equal(places()?.[0]?.[1], true);
    for (const unmount of mounted) unmount();
  }
});

void test("another text on the draft's line marks it, also with no equal line", async () => {
  const { set } = await afterCompare();
  await comment("Return a number", 11);
  set({ main: added(block(11, "import os")) });
  await pickMain();
  assert.deepEqual(places(), [[11, true]]);
});

void test("an old compare with another text on the draft's line does not prove that the line stays", async () => {
  const { set, turn } = await afterCompare();
  const old = added(block(11, "import os"));
  set({ main: old });
  await pickMain();
  await pickOwn();
  await turn({});
  await comment("Return a number", 11);
  await pickMain();
  assert.deepEqual(places(), [[11, true]]);
});

void test("an equal line in an old compare is not the draft's line", async () => {
  const far = block(60, "def b():", NONE);
  const { set, turn } = await afterCompare();
  await turn({ own: added(block(10, "def a():", NONE), far), main: added(far) });
  await pickMain();
  await pickOwn();
  await comment("Return a number", 11);
  set({ main: added(block(30, "x = 1"), far), commit: "c".repeat(40) });
  await pickMain();
  assert.deepEqual(places(), [[11, false]]);
  // The same commit with another diff: the file changed, so this compare is not certain.
  await pickOwn();
  set({ main: added(block(70, "def b():", NONE)) });
  await pickMain();
  assert.deepEqual(places(), [[11, true]]);
  await pickOwn();
  assert.deepEqual(places(), [[11, false]]);
});

void test("a new equal line marks a draft, and an equal line that was there does not", async () => {
  const { turn } = await afterCompare();
  await comment("Return a number", 11);
  await turn({ own: added(block(10, "def a():", NONE), block(60, "def b():", NONE)) });
  assert.deepEqual(places(), [[11, true]]);
  await comment("And here", 61);
  const now = [
    [11, true],
    [63, false],
  ];
  await turn({ own: added(block(10, "def a():", NONE), moved(60, 62, "def b():", NONE)) });
  assert.deepEqual(places(), now);
  // Another look at the same files changes nothing.
  await pickMain();
  await pickOwn();
  assert.deepEqual(places(), now);
});

void test("a new equal line on the draft's old number marks the draft", async () => {
  const { turn } = await afterCompare();
  await comment("Return a number", 11);
  const twice = block(10, "def b():", NONE, "def a():", NONE);
  await turn({ own: added(twice) });
  assert.deepEqual(places(), [[11, true]]);
  // The next diff cannot tell the two lines apart either.
  await turn({ own: added(twice, block(60, "x = 1")) });
  assert.deepEqual(places(), [[11, true]]);
});

void test("a draft gets its mark when its file leaves the diff, and loses it when the line is back", async () => {
  const { turn } = await afterCompare();
  await comment("Return a number", 11);
  await turn({ own: REVIEW });
  assert.deepEqual(places(), [[11, true]]);
  await turn({ own: added(block(10, "def a():", NONE)) });
  assert.deepEqual(places(), [[11, false]]);
});

void test("a draft of a renamed file, or of a line that is now only on the old side, gets a mark", async () => {
  for (const own of [
    { ...added(block(10, "def a():", NONE)), path: "src/main.py", old_path: "src/app.py" },
    added({ old_start: 10, new_start: 10, lines: [" def a():", `-${NONE}`] }),
  ]) {
    const { turn } = await afterCompare();
    await comment("Return a number", 11);
    await turn({ own });
    assert.deepEqual(places(), [[11, true]]);
    for (const unmount of mounted) unmount();
  }
});

void test("the first compare during a turn does not move a draft to an equal line", async () => {
  const twice = (first: string) => ({
    ...FILE,
    hunks: [block(1, "def a():", first, "def b():", NONE)],
  });
  let file = twice(NONE);
  serve(() => [changes({ files: [file] })]);
  const view = await mount();
  await view.render({});
  await click(card());
  await comment("Return a number", 2);
  await view.render({ busy: true });
  file = twice("  return 1");
  await pickMain();
  assert.deepEqual(places(), [[2, true]]);
});

void test("a draft from a read during a turn follows its line after the turn", async () => {
  let file = FILE;
  const held = serveHeld((against) => (against ? changesMain : changes)({ files: [file] }));
  const view = await mount();
  await view.render({});
  await view.render({ busy: true });
  await click(card());
  await comment("Use a constant");
  file = movedFile(30);
  // The user picks a compare before the read at the end of the turn answers.
  held.hold("");
  await view.render({ busy: false });
  assert.deepEqual(places(), [[13, false]]);
  await pickMain();
  assert.deepEqual(places(), [[13, true]]);
  await held.release("");
  await pickOwn();
  assert.deepEqual(places(), [[31, false]]);
  view.unmount();
});

void test("a turn that ends during a compare changes the counts of the card", async () => {
  let count = 1;
  serve((against) => [changes({ file_count: against ? 7 : count })]);
  const view = await mount();
  await view.render({});
  await click(card());
  await pickMain();
  count = 3;
  await view.render({ busy: true });
  await view.render({ busy: false });
  assert.match(card()?.textContent ?? "", /Changed files: 1/);
  await closeDialog();
  assert.match(card()?.textContent ?? "", /Changed files: 3/);
  view.unmount();
});

void test("an answer for the other branch does not fill the closed dialog", async () => {
  const held = serveHeld((against) => changes({ file_count: against ? 7 : 1 }));
  const view = await mount();
  await view.render({});
  await click(card());
  held.hold("main");
  await pickMain();
  await closeDialog();
  held.hold("");
  await held.release("main");
  await click(card());
  assert.match(total() ?? "", /Changed files: 1/);
  await held.release("");
  view.unmount();
});

void test("the first read shows a loader, and a later one keeps the diff dimmed", async () => {
  const held = serveHeld((against) => (against ? changesMain() : changes()));
  const view = await mount();
  await view.render({});
  await click(card());
  held.hold("");
  React.act(() => dialog()!.querySelector<HTMLElement>("[data-slot=dialog-close]")?.click());
  await settle();
  await click(card());
  assert.ok(dialog()!.querySelector("[aria-busy=true]")?.textContent?.includes(FILE.path));
  await held.release("");
  assert.equal(dialog()!.querySelector("[aria-busy=true]"), null);

  held.hold("main");
  await pickMain();
  assert.ok(!dialog()!.textContent!.includes(FILE.path), "the old diff is not under the new name");
  assert.ok(dialog()!.querySelector("[role=status]"), "a loader fills the empty dialog");
  await held.release("main");
  assert.ok(dialog()!.textContent!.includes(FILE.path));
  assert.equal(dialog()!.querySelector("[role=status]"), null);
});

void test("a change of branch during a read teaches only the time of the branch that opened", async (t) => {
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  localStorage.clear();
  resetLayoutHintsForTests();
  const { expectedWait } = await import("@/shared/lib/wait-estimate");
  let now = 0;
  t.mock.method(performance, "now", () => now);
  const held = serveHeld((against) => (against ? changesMain() : changes()));
  const view = await mount();
  await view.render({});
  held.hold("");
  held.hold("main");
  await click(card());
  now = 10_000;
  await pickMain();
  now = 12_000;
  await held.release("main");
  assert.equal(expectedWait("chat-changes"), 2_000);
  await held.release("");
  view.unmount();
});

void test("an older answer that still arrives does not replace a newer one", async () => {
  const held = serveHeld((against) => changes({ file_count: against ? 7 : 1 }));
  const view = await mount();
  await view.render({});
  await click(card());
  held.hold("");
  await view.render({ busy: true });
  await view.render({ busy: false });
  await pickMain();
  assert.match(total() ?? "", /Changed files: 7/);
  await held.release("");
  assert.match(total() ?? "", /Changed files: 7/);
  view.unmount();
});

void test("a closed compare opens again with the chat's own counts, before the new answer", async () => {
  const held = serveHeld((against) => changes({ file_count: against ? 7 : 1 }));
  const view = await mount();
  await view.render({});
  await click(card());
  await pickMain();
  assert.match(total() ?? "", /Changed files: 7/);
  held.hold("");
  await closeDialog();
  await click(card());
  assert.match(total() ?? "", /Changed files: 1/);
  await held.release("");
  view.unmount();
});

void test("another branch gives another diff, and a failure hides the old one", async () => {
  let down = false;
  const calls = serve((against) => {
    if (down) return [{ detail: "GitHub could not compare acme/shop." }, 409];
    return [against ? changes({ files: [{ ...FILE, path: "other.py" }] }) : changes()];
  });
  const view = await mount();
  await view.render({});
  await click(card());
  await pickMain();
  assert.equal(
    calls.at(-1),
    "/agent/conversations/chat-1/changes?repository=acme%2Fshop&against=main",
  );
  assert.ok(dialog()?.querySelector('[data-changed-file="other.py"]'));
  down = true;
  await view.render({ busy: true });
  await view.render({ busy: false });
  assert.match(
    dialog()?.querySelector("[role=alert]")?.textContent ?? "",
    /could not compare acme\/shop/,
  );
  assert.equal(dialog()?.querySelector("[data-changed-file]"), null);
  down = false;
  await click(button(dialog(), "Try again"));
  assert.ok(dialog()?.querySelector('[data-changed-file="other.py"]'));
  view.unmount();
});

void test("the card gives the composer's comment chips a place to open, and takes it back", async () => {
  serve(() => [changes()]);
  const view = await mount();
  await view.render({});
  assert.ok(wizard?.viewChanges);
  React.act(() => wizard?.viewChanges?.("src/app.py"));
  await settle();
  assert.ok(dialog());
  await view.render(null);
  assert.equal(wizard?.viewChanges, null);

  const pane = () => undefined;
  React.act(() => wizard?.setViewChanges(pane));
  await view.render({});
  assert.equal(wizard?.viewChanges, pane);
  view.unmount();
});

void test("each repository has its own card, and a comment names the added repository's folder", async () => {
  const folder = "added-repos/acme__site/repo";
  const calls = serve((_against, repository) => [
    repository === "acme/site" ? changes({ repository, folder }) : changes(),
  ]);
  const view = await mount();
  await view.render({ extras: ["acme/site"] });
  const cards = () => [
    ...document.querySelectorAll<HTMLElement>("[data-testid=chat-changes-card]"),
  ];
  assert.equal(calls.length, 2);
  assert.deepEqual(
    cards().map((el) => el.querySelector("bdi")?.textContent),
    ["acme/shop", "acme/site"],
  );

  // Both repositories changed a file with the same path, so the chip must open the right one.
  React.act(() => wizard?.viewChanges?.(`${folder}/src/app.py`));
  await settle();
  assert.ok(dialog()?.querySelector(`[data-changed-file="${folder}/src/app.py"]`));
  await comment("Second");
  assert.equal(wizard?.lineComments[0]?.path, `${folder}/src/app.py`);

  // A repository that leaves the chat takes its comments with it.
  await view.render({});
  assert.equal(cards().length, 1);
  assert.equal(wizard?.lineComments.length, 0);
  React.act(() => wizard?.viewChanges?.("src/app.py"));
  await settle();
  assert.ok(dialog()?.querySelector('[data-changed-file="src/app.py"]'));
  view.unmount();
});

/** Open the diff of one file, and return how a turn changes that file. */
async function openFile(first: ChatChangedFile) {
  let file = first;
  serve(() => [changes({ files: [file] })]);
  const view = await mount();
  await view.render({});
  await click(card());
  return async (next: ChatChangedFile) => {
    file = next;
    await view.render({ busy: true });
    await view.render({ busy: false });
  };
}

void test("a draft on one of several equal records gets a mark when the records change", async () => {
  const record = (name: string) => ["{", `  "name": "${name}"`, '  "enabled": true', "}"];
  const list = (...names: string[]) => added(block(1, ...names.flatMap(record)));
  for (const [before, line, after] of [
    [["mail"], 3, ["audit", "mail"]],
    [["mail", "sms"], 3, ["audit", "mail", "sms"]],
    [["audit", "mail", "sms"], 7, ["mail", "sms"]],
    [["mail", "sms"], 3, ["sms", "mail"]],
  ] as const) {
    const turn = await openFile(list(...before));
    await comment("Turn this off", line);
    await turn(list(...after));
    assert.deepEqual(places(), [[line, true]], `${before} to ${after}`);
    for (const unmount of mounted) unmount();
  }
  // The hunk of the draft moved, and an equal line took its number.
  const turn = await openFile(added(block(20, NONE, "x = 1")));
  await comment("Return a number", 20);
  await turn(added(block(20, NONE, "y = 1"), block(40, NONE, "x = 1")));
  assert.deepEqual(places(), [[20, true]]);
});

const CODE = { old_start: 40, new_start: 41, lines: ["+tax = total * rate", "+total = price"] };
const typed = () => dialog()?.querySelector("textarea")?.value;

void test("the words in an open comment box stay on their line when a turn moves it", async () => {
  const turn = await openFile(added(CODE));
  await click(button(dialog(), "Comment on line 41"));
  typeWords("Round this");
  await turn(added(block(1, "import math"), { ...CODE, new_start: 42 }));
  assert.equal(typed(), "Round this");
  await press("Enter");
  assert.deepEqual(places(), [[42, false]]);
  assert.deepEqual(sentLines(), [[42, "tax = total * rate"]]);
  assert.match(dialog()?.textContent ?? "", /import math/);

  // The same for the words of an edit, also when the file leaves the diff.
  await click(button(dialog(), "Edit comment"));
  typeWords("Round this up");
  await turn(REVIEW);
  assert.equal(typed(), "Round this up");
  assert.deepEqual(places(), [[42, false]]);
  await press("Enter");
  assert.deepEqual(
    wizard?.lineComments.map((c) => [c.line, c.text, !!c.changed]),
    [[42, "Round this up", true]],
  );
  assert.ok(dialog()?.querySelector('[data-changed-file="lib/util.py"]'));

  // A picked branch closes the box, and the answer that waited does not come under its name.
  await click(button(dialog(), "Comment on line 1"));
  await turn(FILE);
  await pickMain();
  assert.equal(typed(), undefined);
  assert.ok(dialog()?.querySelector('[data-changed-file="src/app.py"]'));
});

void test("a second comment box keeps the diff that the user reads", async () => {
  const lines = ["alpha", "beta"];
  const turn = await openFile(added(block(40, ...lines)));
  await click(button(dialog(), "Comment on line 40"));
  await turn(added(moved(40, 41, ...lines)));
  // The newer diff waits, so line 41 still shows "beta".
  await click(button(dialog(), "Comment on line 41"));
  typeWords("About beta");
  await press("Enter");
  assert.deepEqual(sentLines(), [[42, "beta"]]);
  assert.deepEqual(places(), [[42, false]]);
});

void test("another line or Escape does not drop the words in an open comment box", async () => {
  await openFile(added(block(40, "alpha", "beta")));
  await click(button(dialog(), "Comment on line 40"));
  typeWords("About alpha");
  await click(button(dialog(), "Comment on line 41"));
  assert.equal(typed(), "About alpha");
  await press("Escape");
  assert.equal(typed(), "About alpha");
  await press("Enter");
  assert.deepEqual(sentLines(), [[40, "alpha"]]);

  await click(button(dialog(), "Comment on line 41"));
  await press("Escape");
  assert.ok(dialog(), "Escape closes the empty box, not the dialog");
  assert.equal(typed(), undefined);

  await click(button(dialog(), "Comment on line 41"));
  typeWords("About beta");
  await press("Escape", "button");
  assert.equal(typed(), "About beta");
  typeWords("");
  await press("Escape", "button");
  assert.ok(!dialog(), "Escape outside an empty box closes the dialog");
});

/** A line of the model knows the record that it belongs to. */
interface ModelLine {
  text: string;
  record: number;
}

/** The hunks between two texts, with three lines of context, like the server's ones. */
function hunksBetween(before: readonly ModelLine[], now: readonly ModelLine[]) {
  const text = (lines: readonly ModelLine[]) => lines.map((line) => line.text).join("\n");
  const lines = diffLines(text(before), text(now));
  return diffBlocks(lines, 3).flatMap((block) => {
    if (block.kind !== "lines") return [];
    const at = lines.indexOf(block.lines[0]!);
    const above = lines.slice(0, at);
    return {
      old_start: above.filter((line) => line.kind !== "add").length + 1,
      new_start: above.filter((line) => line.kind !== "del").length + 1,
      lines: block.lines.map(
        ({ kind, text: row }) => ({ same: " ", add: "+", del: "-" })[kind] + row,
      ),
    };
  });
}

void test("in random edits of equal records, each draft without a mark is on its own line", () => {
  let seed = 7;
  const random = (end: number) => {
    seed = (Math.imul(seed, 1103515245) + 12345) >>> 0;
    return (seed >>> 8) % end;
  };
  let records = 0;
  // The records differ only in the name, which is the first or the last line inside.
  const record = (): ModelLine[] => {
    const id = ++records;
    const inner = Array.from({ length: random(9) }, (_, n) => `  key${n}: 1`);
    const name = `  name: ${id}`;
    const body = random(2) ? [name, ...inner] : [...inner, name];
    return ["{", ...body, "}"].map((text) => ({ text, record: id }));
  };
  const list = (length: number) => Array.from({ length }, record);
  const edit = (file: ModelLine[][]) => {
    const next = [...file];
    const at = random(next.length);
    const own = next[at]!;
    const line = random(own.length);
    const to = random(next.length + 1);
    const kind = random(6);
    if (kind === 0) next.splice(to, 0, record());
    else if (kind === 1 && next.length > 1) next.splice(at, 1);
    else if (kind === 2) next.splice(to, 0, ...next.splice(at, 1));
    else if (kind === 3) next[at] = record();
    else if (kind === 4) next[at] = own.toSpliced(line, 1, { ...own[line]!, text: "  new: 1" });
    else next[at] = own.toSpliced(line, 0, { ...own[line]!, text: "  key0: 1" });
    return next;
  };
  const counts = { kept: 0, moved: 0, marked: 0 };
  for (let round = 0; round < 1500; round++) {
    const bases = { a: list(random(5)), b: list(random(5)) };
    let file = [...bases.a, ...(random(2) ? list(1) : [])];
    if (!file.length) file = list(2);
    file = edit(file);
    let state = 1;
    const answers = new Map<string | null, Answer>();
    const answer = (commit: "a" | "b"): Answer => ({
      ...changes({
        commit,
        files: [{ ...FILE, hunks: hunksBetween(bases[commit].flat(), file.flat()) }],
      }),
      state,
    });
    const first = answer("a");
    answers.set("a", first);
    // One draft on each line that the diff shows.
    let drafts = first.files[0]!.hunks.flatMap((hunk) =>
      hunk.lines
        .filter((row) => row[0] !== "-")
        .map((_, n) => {
          const line = hunk.new_start + n;
          const draft = { path: FILE.path, line, text: "Why?" };
          return {
            on: file.flat()[line - 1]!,
            from: line,
            draft: withOrigin(draft, { card: "card", answer: first, file: first.files[0]! }),
          };
        }),
    );
    for (let step = 0; step < 4; step++) {
      if (random(3)) {
        state++;
        for (let n = random(3); n >= 0; n--) file = edit(file);
      }
      const now = answer(random(3) ? "a" : "b");
      const before = answers.get(now.commit);
      answers.set(now.commit, now);
      drafts = drafts.map(({ draft, ...rest }) => ({
        ...rest,
        draft: placeDraft(draft, { card: "card", prefix: "", now, before }),
      }));
      for (const { draft, on, from } of drafts) {
        counts[draft.changed ? "marked" : draft.line === from ? "kept" : "moved"]++;
        if (!draft.changed) assert.deepEqual(file.flat()[draft.line - 1], on, `round ${round}`);
        else if (state === 1) assert.fail(`round ${round}: a mark with no change`);
      }
    }
  }
  // The rule also finds lines: it does not mark all of them.
  assert.ok(counts.moved > 100 && counts.kept > 1000 && counts.marked > 1000, String(counts));
});

/** Open the scope list of a local chat's dialog and pick the choice at `index`. */
async function pickScope(index: number) {
  const key = async (el: Element | null | undefined) => {
    assert.ok(el);
    React.act(() => {
      (el as HTMLElement).focus();
      el.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      );
    });
    await settle();
  };
  await key(dialog()?.querySelector("[role=combobox]"));
  await key(document.querySelectorAll("[role=option]")[index]);
}

/** The queries of the changes route, in order, for a local chat with two turns. */
async function openLocal(over: Partial<ChatChanges> = {}) {
  const calls = serve(() => [
    changes({ repository: "shop", folder: "", turns: [1, 2], ...over }),
  ]);
  const view = await mount();
  await view.render({ local: true });
  await click(card());
  return () => calls.map((call) => new URLSearchParams(call.split("?")[1]));
}

void test("a local chat shows one turn, and the card keeps its own counts", async () => {
  const queries = await openLocal();
  assert.equal(queries()[0]?.get("repository"), "");
  assert.match(dialog()?.textContent ?? "", /shop/);
  // Uncommitted, against a branch, then the newest turn.
  await pickScope(2);
  assert.equal(queries().at(-1)?.get("turn"), "2");
  await closeDialog();
  assert.equal(queries().at(-1)?.get("turn"), null);
});

void test("a local folder with no changes still opens its turns", async () => {
  const queries = await openLocal({ files: [], file_count: 0, added: 0, removed: 0 });
  await pickScope(3);
  assert.equal(queries().at(-1)?.get("turn"), "1");
});

void test("a local chat compares with its base branch", async () => {
  serve(() => [changes()]);
  const plain = globalThis.fetch;
  const asked: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "https://example.test");
    if (url.pathname.endsWith("/changes")) asked.push(url.searchParams.get("against") ?? "");
    if (!url.pathname.endsWith("/branches")) return plain(input);
    return new Response(
      JSON.stringify({ git: true, current: "dev", base: "main", branches: [], busy_chats: [] }),
      { headers: { "content-type": "application/json" } },
    );
  }) as typeof fetch;
  const view = await mount();
  await view.render({ local: true });
  await click(card());
  await pickScope(1);
  assert.equal(asked.at(-1), "main");
});

void test("the white space button asks for a diff without it", async () => {
  const queries = await openLocal();
  const toggle = dialog()?.querySelector("[aria-pressed]");
  await click(toggle);
  assert.equal(queries().at(-1)?.get("ignore_space"), "true");
  assert.equal(toggle?.getAttribute("aria-pressed"), "true");
});

void test("a local chat opens its changes as the settings say", async () => {
  const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const files = () =>
    [...dialog()!.querySelectorAll("[data-changed-file] button[aria-expanded]")].map((header) =>
      header.getAttribute("aria-expanded"),
    );
  try {
    await openLocal({ files: [FILE, REVIEW], file_count: 2 });
    assert.deepEqual(files(), ["true", "true"]);
    await closeDialog();
    React.act(() => setDevicePrefs({ diffHideSpace: true, diffFiles: "closed" }));
    const queries = await openLocal({ files: [FILE, REVIEW], file_count: 2 });
    assert.equal(queries()[0]?.get("ignore_space"), null, "the card counts every line");
    assert.equal(queries().at(-1)?.get("ignore_space"), "true");
    assert.deepEqual(files(), ["false", "false"]);
  } finally {
    React.act(() => setDevicePrefs(DEFAULT_DEVICE_PREFS));
  }
});

void test("a button puts the old and the new lines side by side", async () => {
  await openLocal();
  const numbers = () => dialog()?.textContent?.match(/keep/g)?.length;
  assert.equal(numbers(), 1);
  await click(button(dialog(), "Split diff"));
  assert.equal(numbers(), 2);
  assert.match(JSON.stringify({ ...localStorage }), /diffLayout\\*":\\*"split/, "a reload keeps it");
  await closeDialog();
  await openLocal();
  assert.equal(numbers(), 2);
  await click(button(dialog(), "Unified diff"));
  assert.equal(numbers(), 1);
});

void test("an engine chat shows one commit of its branch", async () => {
  noteEngineChat({ id: "engine-1", folder: "/shop", worktreePath: null, status: "idle" } as never);
  const patch =
    "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-one\n+two\n";
  const previews: Array<{ source: string; commitSha?: string }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const { args } = JSON.parse(String(init?.body ?? "{}")) as { args: unknown[] };
    const method = String(input).split("/v1/")[1];
    if (method === "changes/preview") previews.push(args[1] as (typeof previews)[number]);
    const results: Record<string, unknown> = {
      "changes/preview": { patch, truncated: false, headRef: "dev", commit: "abc" },
      "changes/commits": { commits: [{ sha: "c0ffee12345", subject: "Fix the shop" }] },
    };
    return new Response(JSON.stringify({ result: results[method ?? ""] ?? [] }), {
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  const view = await mount();
  await view.render({ local: true, chatId: "engine-1" });
  await click(card());
  await pickScope(2);
  assert.deepEqual(previews.at(-1), {
    source: "commit",
    commitSha: "c0ffee12345",
    repository: "",
    ignoreWhitespace: false,
  });
  assert.match(dialog()?.querySelector("[role=combobox]")?.textContent ?? "", /c0ffee1 Fix the shop/);
});

void test("a pull over the add buttons comments on all those lines", async () => {
  await openLocal();
  const adds = [
    ...(dialog()?.querySelectorAll<HTMLElement>("[data-changed-file] button[aria-label]") ?? []),
  ].filter((el) => /\d+$/.test(el.getAttribute("aria-label") ?? ""));
  const at = (line: number) =>
    adds.find((el) => el.getAttribute("aria-label")?.endsWith(` ${line}`));
  const send = (el: Element | undefined, type: string) => {
    assert.ok(el);
    React.act(() => {
      el.dispatchEvent(
        new dom.window.MouseEvent(type, { bubbles: true, cancelable: true, button: 0 }),
      );
    });
  };
  send(at(12), "pointerdown");
  // React makes pointerenter from pointerover.
  send(at(14), "pointerover");
  send(at(14), "pointerup");
  await settle();
  typeWords("Join these.");
  await press("Enter");
  const [comment] = wizard?.lineComments ?? [];
  assert.deepEqual([comment?.line, comment?.endLine], [12, 14]);
});

void test("the find bar opens in the dialog, opens a closed file with a match, and takes Escape", async (t) => {
  // The bar opens only in a view that has a size and scrolls, and jsdom has no layout.
  t.mock.method(dom.window.Element.prototype, "getClientRects", () => [{}]);
  dom.window.Range.prototype.getBoundingClientRect = () => new dom.window.DOMRect();
  await openLocal({ files: [FILE, REVIEW], file_count: 2 });
  const header = dialog()?.querySelector<HTMLElement>(`[data-changed-file$="${REVIEW.path}"] button`);
  if (header?.getAttribute("aria-expanded") === "true") await click(header);
  dialog()!.querySelector<HTMLElement>(".overflow-y-auto")!.style.overflowY = "auto";
  React.act(() => {
    dom.window.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "f", code: "KeyF", ctrlKey: true, cancelable: true }),
    );
  });
  await settle();
  const input = dialog()?.querySelector<HTMLInputElement>("[role=search] input");
  assert.ok(input);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set?.call(
      input,
      "pass",
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  // The pause after typing, the mark on the file, then the bar's next look.
  for (let n = 0; n < 3; n++)
    await React.act(() => new Promise<void>((done) => setTimeout(done, 250)));
  assert.ok(dialog()?.querySelector("[data-find-step]"));
  assert.equal(header?.getAttribute("aria-expanded"), "true");
  React.act(() => {
    input.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
    );
  });
  await settle();
  assert.ok(dialog());
  assert.equal(dialog()?.querySelector("[role=search]"), null);
});

void test("an engine chat opens the unchanged lines of a file in a nested repository", async () => {
  const { msg } = await import("@/shared/lib/messages");
  noteEngineChat({ id: "engine-2", folder: "/shop", worktreePath: null, status: "idle" } as never);
  const patch =
    "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-one\n+two\n";
  const asked: unknown[] = [];
  let after = "two\nfar away\n";
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const { args } = JSON.parse(String(init?.body ?? "{}")) as { args: [string, { repository?: string }?] };
    const method = String(input).split("/v1/")[1];
    if (method === "changes/fileContents") asked.push(args[1]);
    const nested = args[1]?.repository === "lib";
    const results: Record<string, unknown> = {
      "changes/repositories": ["lib"],
      "changes/preview": { patch: nested ? patch : "", truncated: false, baseRef: "HEAD", headRef: "dev", commit: "abc" },
      "changes/commits": { commits: [] },
      "changes/fileContents": { before: "one\nfar away\n", after },
    };
    return new Response(JSON.stringify({ result: results[method ?? ""] ?? [] }), {
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  const view = await mount();
  await view.render({ local: true, chatId: "engine-2" });
  await click(card());
  const button = () =>
    dialog()?.querySelector<HTMLElement>(`[aria-label="${msg("pull_requests.unchanged_lines")}"]`);
  assert.doesNotMatch(dialog()?.textContent ?? "", /far away/);
  await click(button());
  assert.match(dialog()?.textContent ?? "", /far away/);
  assert.deepEqual(asked, [
    { source: "working-tree", change: "edited", baseRef: "HEAD", headRef: "dev", oldPath: "a.py", path: "a.py", repository: "lib" },
  ]);
  await click(button());
  after = "other\n";
  await click(button());
  assert.doesNotMatch(dialog()?.textContent ?? "", /far away/);
  assert.ok(dialog()?.textContent?.includes(msg("pull_requests.file_changed")));
});

/** A chat of the engine with one commit in its folder, and the links that its pane shows. */
async function linkChat(id: string, head: (sha: string) => Promise<string> | string) {
  const { PANE_TAB_OPEN_EVENT, markPaneTabShown } =
    await import("@/features/artifacts/tabs/registry");
  noteEngineChat({ id, folder: "/shop", worktreePath: null, status: "idle" } as never);
  const pulls: string[] = [];
  const pane = (event: Event) => {
    pulls.push((event as CustomEvent<{ ref: string }>).detail.ref);
    markPaneTabShown();
  };
  window.addEventListener(PANE_TAB_OPEN_EVENT, pane);
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const { args } = JSON.parse(String(init?.body ?? "{}")) as { args: unknown[] };
    const method = String(input).split("/v1/")[1] ?? "";
    const { commitSha } = (args?.[1] ?? {}) as { commitSha?: string };
    const patch = commitSha
      ? "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-one\n+linked\n"
      : "";
    if (method === "pullReviews/locate" && String(args[0]).includes("elsewhere"))
      return Response.json({ code: "refused", message: "raw" }, { status: 409 });
    const results: Record<string, unknown> = {
      "changes/preview": {
        patch,
        truncated: false,
        headRef: commitSha ? await head(commitSha) : "dev",
        commit: null,
      },
      "changes/commits": { commits: [] },
      "pullReviews/locate": {},
    };
    return Response.json({ result: results[method] ?? [] });
  }) as typeof fetch;
  const { ToastContainer } = await import("react-toastify");
  const toasts = createRoot(document.body.appendChild(document.createElement("div")));
  React.act(() => toasts.render(<ToastContainer />));
  const view = await mount();
  await view.render({ local: true, chatId: id });
  await settle();
  const { openInApp } = await import("@/shared/lib/in-app-links");
  const follow = (link: string) => {
    const event = new dom.window.MouseEvent("click", { cancelable: true });
    React.act(() => openInApp(event as never, link));
    return event.defaultPrevented;
  };
  const end = () => {
    window.removeEventListener(PANE_TAB_OPEN_EVENT, pane);
    React.act(() => toasts.unmount());
  };
  return { view, pulls, follow, end };
}

const SHA = "c0ffee1".padEnd(40, "0");
const SHOP = "https://github.com/acme/shop";

void test("a commit link shows a commit of the chat's folder, also when the folder has no changes", async () => {
  const chat = await linkChat("engine-3", (sha) => sha);
  assert.equal(card(), null);
  assert.equal(chat.follow(`${SHOP}/commit/${SHA}`), true);
  await settle();
  await settle();
  assert.match(dialog()?.textContent ?? "", /linked/);
  assert.match(dialog()?.querySelector("[role=combobox]")?.textContent ?? "", /c0ffee1/);
  assert.deepEqual(chat.pulls, []);
  await closeDialog();
  assert.equal(dialog(), null);
  chat.end();
});

void test("a pull request link opens with its place, and a commit that is not here opens the pull request", async () => {
  const chat = await linkChat("engine-4", () => "dev");
  const comment = `${SHOP}/pull/7#issuecomment-5`;
  const commit = `${SHOP}/pull/7/commits/${SHA}`;
  assert.equal(chat.follow(comment), true);
  assert.equal(chat.follow(commit), true);
  assert.deepEqual(chat.pulls, [comment]);
  await settle();
  assert.deepEqual(chat.pulls, [comment, commit]);
  assert.equal(dialog(), null);
  assert.equal(chat.follow(`${SHOP}/issues/7`), false);
  chat.end();
});

void test("a commit link that the chat does not know asks before it leaves the app", async (t) => {
  const chat = await linkChat("engine-5", () => "dev");
  const left = t.mock.method(window, "open", () => null);
  const link = `https://github.com/other/thing/commit/${SHA}`;
  assert.equal(chat.follow(link), true);
  await settle();
  assert.equal(left.mock.callCount(), 0);
  assert.ok(document.body.textContent?.includes(msg("agent.changes.link_elsewhere")));
  const button = [...document.querySelectorAll("button")].find(
    (el) => el.textContent === msg("agent.changes.open_link"),
  );
  await click(button);
  assert.equal(left.mock.calls[0]?.arguments[0], link);
  chat.end();
});

void test("a pull request of another host opens only when the engine knows the host", async () => {
  const chat = await linkChat("engine-7", () => "dev");
  const known = "https://git.shop.test/acme/shop/pulls/7#issuecomment-5";
  assert.equal(chat.follow(known), true);
  await settle();
  assert.deepEqual(chat.pulls, [known]);
  assert.equal(chat.follow("https://elsewhere.test/acme/shop/pulls/7"), true);
  await settle();
  assert.deepEqual(chat.pulls, [known]);
  assert.ok(document.body.textContent?.includes(msg("agent.changes.link_elsewhere")));
  assert.doesNotMatch(document.body.textContent ?? "", /raw/);
  chat.end();
});

void test("only the newest link opens, and none after the chat goes away", async () => {
  const held: Array<(value: string) => void> = [];
  const chat = await linkChat("engine-6", () => new Promise((done) => held.push(done)));
  const pull = `${SHOP}/pull/8`;
  chat.follow(`${SHOP}/commit/${SHA}`);
  chat.follow(pull);
  held.shift()?.(SHA);
  await settle();
  assert.equal(dialog(), null);
  assert.deepEqual(chat.pulls, [pull]);
  chat.follow(`${SHOP}/pull/9/commits/${SHA}`);
  await chat.view.render(null);
  held.shift()?.("dev");
  await settle();
  assert.deepEqual(chat.pulls, [pull]);
  chat.end();
});
