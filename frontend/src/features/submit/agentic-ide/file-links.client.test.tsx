/*
 * File links in a chat: the panel, the dialog, the right-click menu and the
 * double-click on inline code, for each place that a chat's files can be.
 * file-links.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM, VirtualConsole } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { RepoSource } from "../lib/repo-files";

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

Object.assign(globalThis, {
  localStorage: dom.window.localStorage,
  DOMParser: dom.window.DOMParser,
  NodeFilter: dom.window.NodeFilter,
  DOMRect: class {
    static fromRect(r: object) {
      return { ...emptyRect(), ...r };
    }
  },
});
// The clipboard is always this fake: no test may reach the real one.
let copied: string[] = [];
let copiedImages: string[] = [];
class FakeClipboardItem {
  constructor(public parts: Record<string, Promise<Blob>>) {}
}
Object.defineProperty(dom.window.navigator, "clipboard", {
  configurable: true,
  value: {
    writeText: async (text: string) => void copied.push(text),
    write: async (items: FakeClipboardItem[]) => {
      for (const [type, blob] of Object.entries(items[0]!.parts))
        copiedImages.push(`${type}:${(await blob).size}`);
    },
  },
});
const saved: Array<{ name: string; blob: Blob }> = [];
let lastBlob: Blob = new Blob();
URL.createObjectURL = (blob) => {
  lastBlob = blob as Blob;
  return "blob:test";
};
URL.revokeObjectURL = () => {};
dom.window.HTMLAnchorElement.prototype.click = function () {
  saved.push({ name: this.download, blob: lastBlob });
};

const { createRoot } = await import("react-dom/client");
const { EditorView } = await import("@codemirror/view");
const { ToastContainer, toast } = await import("react-toastify");
const { AgenticIde } = await import("./AgenticIde");
const { ChatFileLinks } = await import("@/features/agent-panel/components/chat-file-links");
const { WizardStateProvider } = await import("@/features/agent-panel");
const { MessageMarkdown } = await import("@/shared/ui/agent/message-markdown");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { joinPastes } = await import("@/shared/ui/agent/pasted-text");
const { SessionProvider } = await import("next-auth/react");

type Desktop = NonNullable<typeof window.skynetDesktop>;
const calls: unknown[][] = [];
const mac = {
  openFile: async (...args: unknown[]) => (calls.push(["open", ...args]), true),
  copyFile: async (...args: unknown[]) => (calls.push(["copy", ...args]), true),
  copyReceivedFile: async (name: string, bytes: Uint8Array) => (
    calls.push(["received", name, new TextDecoder().decode(bytes)]), true
  ),
} as unknown as Desktop;

const TEXT: Record<string, string> = {
  "src/a.py": Array.from({ length: 40 }, (_, i) => `x${i + 1} = 1`).join("\n"),
  "docs/plan.md": "# Plan\n\nSee `../src/a.py:3` and [guide](guide.md).",
  "docs/guide.md": "# Guide",
};
const ISSUES = {
  "img/logo.png": "binary",
  "doc/paper.pdf": "binary",
  "data/raw.bin": "binary",
  "data/huge.csv": "too_large",
} as const;
const FOLDER = "/Users/dana/app";
const repoAt = (origin: RepoSource["origin"]): RepoSource => ({
  folder: "app",
  tree: Promise.resolve({
    children: new Map(),
    files: new Set([...Object.keys(TEXT), ...Object.keys(ISSUES)]),
  }),
  read: async (path) =>
    path in ISSUES
      ? { issue: ISSUES[path as keyof typeof ISSUES] }
      : path in TEXT
        ? { text: TEXT[path]! }
        : { issue: "missing" },
  origin,
});
const hosted = repoAt({ kind: "host", host: "github", repository: "o/r", ref: "main" });
const local = repoAt({ kind: "local", folder: FOLDER });

let fetches: string[] = [];
let answer: (signal?: AbortSignal | null) => Promise<Response>;
globalThis.fetch = (async (input: unknown, init?: RequestInit) => {
  const url = String(input);
  if (!url.includes("/raw?")) return new Response("{}", { status: 200 });
  fetches.push(url);
  return answer(init?.signal);
}) as typeof fetch;

after(() => dom.window.close());
beforeEach(() => {
  calls.length = saved.length = 0;
  copied = [];
  copiedImages = [];
  fetches = [];
  answer = async () => new Response("bytes", { headers: { "content-length": "5" } });
});
afterEach(async () => {
  delete window.skynetDesktop;
  delete (globalThis as { ClipboardItem?: unknown }).ClipboardItem;
  localStorage.clear();
  setDevicePrefs({ fileLinkTarget: "panel" });
  setDevicePrefs({ selectInlineCode: false });
  await React.act(async () => toast.dismiss());
  assert.deepEqual(
    pageErrors.splice(0).map((error) => error.stack ?? error.message),
    [],
    "no uncaught page errors",
  );
});

const flush = () =>
  React.act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 2));
  });

/** Wait for what a lazy part or a file read brings. */
async function until(ready: () => unknown, what: string) {
  for (let i = 0; i < 200 && !ready(); i++) await flush();
  assert.ok(ready(), what);
}

async function chat(
  content: string,
  repo: RepoSource | null,
  {
    texts = { "src/run.py": "go = 1\n" },
    folder = null,
    messages = [],
  }: {
    texts?: Record<string, string>;
    folder?: string | null;
    messages?: Array<{ role: string; content: string }>;
  } = {},
) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider session={null}>
        <WizardStateProvider>
          <AgenticIde
            chat={
              <ChatFileLinks folder={folder} messages={messages}>
                <MessageMarkdown content={content} />
              </ChatFileLinks>
            }
            texts={texts}
            repo={repo}
            busy={false}
            onWrite={() => {}}
          />
        </WizardStateProvider>
        <ToastContainer />
      </SessionProvider>,
    ),
  );
  await flush();
  return {
    container,
    link: (text: string) =>
      [
        ...container.querySelectorAll<HTMLElement>(".md-root .md-file-link button, .md-root a"),
      ].find((el) => el.textContent === text)!,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}
const fire = async (el: Element, type: string, init: MouseEventInit = {}) => {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init });
  await React.act(async () => void el.dispatchEvent(event));
  await flush();
  return event;
};
const click = (el: Element, init?: MouseEventInit) => fire(el, "click", init);
const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]');
const inDialog = (label: string) =>
  dialog()!.querySelector<HTMLElement>(`button[aria-label="${label}"]`);
const paneTab = (root: ParentNode, path: string) =>
  [...root.querySelectorAll<HTMLElement>("button > span[title]")].find((s) => s.title === path);
const items = () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')];
const labels = () => items().map((el) => el.textContent!.trim());
const choose = async (label: string) => {
  const item = items().find((el) => el.textContent!.trim() === label);
  assert.ok(item, `${label} in ${labels().join(", ")}`);
  await click(item);
};
const toasts = () => document.querySelector(".Toastify")?.textContent ?? "";

void test("by default a link opens the file in a panel tab, at its line", async () => {
  const page = await chat("See `src/a.py:12`.", hosted);
  await click(page.link("src/a.py:12"));
  assert.ok(!dialog(), "no dialog");
  assert.ok(paneTab(page.container, "src/a.py"), "a tab for the file");
  await until(() => page.container.querySelector(".cm-ide-line"), "the line is marked");
  assert.equal(page.container.querySelector(".cm-ide-line")?.textContent, "x12 = 1");
  await page.unmount();
});

void test("the dialog opens over the open diff, and closing gives the focus back", async () => {
  setDevicePrefs({ fileLinkTarget: "dialog" });
  const page = await chat("See `src/a.py:12`.", hosted);
  const pane = page.container.querySelector('section[aria-label="Pane"]')!;
  assert.ok(pane.querySelector('header[title="src/run.py"]'), "the draft's diff is open");
  const before = pane.innerHTML;
  const link = page.link("src/a.py:12");
  link.focus();
  await click(link);
  assert.ok(dialog(), "the dialog is open");
  assert.equal(
    document.getElementById(dialog()!.getAttribute("aria-labelledby")!)?.querySelector(".sr-only")
      ?.textContent,
    "src/a.py",
  );
  await until(() => dialog()!.querySelector(".cm-ide-line"), "the line is marked");
  assert.equal(dialog()!.querySelector(".cm-ide-line")?.textContent, "x12 = 1");
  const editor = EditorView.findFromDOM(dialog()!.querySelector<HTMLElement>(".cm-editor")!)!;
  assert.ok(editor.state.readOnly, "the dialog only reads");
  assert.ok(pane.innerHTML === before, "the pane does not change");
  await React.act(async () => {
    document.activeElement!.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
    );
  });
  await flush();
  await until(() => !dialog(), "Escape closes the dialog");
  assert.ok(document.activeElement === link, "the link has the focus again");
  assert.ok(pane.innerHTML === before, "the pane is as it was");
  await page.unmount();
});

void test("Open in panel moves the file to a tab at the same line", async () => {
  setDevicePrefs({ fileLinkTarget: "dialog" });
  const page = await chat("See `src/a.py:12`.", hosted);
  await click(page.link("src/a.py:12"));
  await click(inDialog("Open in panel")!);
  await until(() => !dialog(), "the dialog closes");
  await until(() => page.container.querySelector(".cm-ide-line"), "the panel marks the line");
  assert.ok(paneTab(page.container, "src/a.py"));
  assert.equal(page.container.querySelector(".cm-ide-line")?.textContent, "x12 = 1");
  await page.unmount();
});

void test("a link in rendered Markdown opens in the same dialog, from that file's folder", async () => {
  setDevicePrefs({ fileLinkTarget: "dialog" });
  const page = await chat("Read [the plan](docs/plan.md).", hosted);
  const event = await click(page.link("the plan"));
  assert.ok(event.defaultPrevented, "the browser does not follow the link");
  const title = () => dialog()!.querySelector("h1")?.textContent;
  await until(() => title() === "Plan", "Markdown shows rendered");
  await click([...dialog()!.querySelectorAll("a")].find((a) => a.textContent === "guide")!);
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 1);
  await until(() => title() === "Guide", "the second file is in the same dialog");
  await page.unmount();
});

void test("each kind of file has a clear state in the dialog", async () => {
  setDevicePrefs({ fileLinkTarget: "dialog" });
  const page = await chat(
    "`img/logo.png` `doc/paper.pdf` `data/raw.bin` `data/huge.csv` `src/gone.py` `/etc/app.conf`",
    hosted,
  );
  const shows = async (name: string) => {
    await click(page.link(name));
    return dialog()!;
  };
  await shows("img/logo.png");
  await until(() => dialog()!.querySelector('img[src="blob:test"]'), "the image shows");
  assert.equal(lastBlob.type, "image/png");
  await shows("doc/paper.pdf");
  await until(() => dialog()!.querySelector('iframe[src="blob:test"]'), "the PDF shows");
  assert.equal(lastBlob.type, "application/pdf");
  const notes = new Set<string>();
  for (const name of ["data/raw.bin", "data/huge.csv", "src/gone.py", "/etc/app.conf"])
    notes.add((await shows(name)).querySelector("p.p-6")?.textContent ?? "");
  assert.equal(notes.size, 4, [...notes].join(" | "));
  assert.ok(!notes.has(""));
  assert.ok(!inDialog("Open in panel"), "the panel cannot show a file outside the project");
  await page.unmount();
});

void test("a too large image shows its limit instead of a broken picture", async () => {
  setDevicePrefs({ fileLinkTarget: "dialog" });
  answer = async () => new Response("", { status: 413 });
  const page = await chat("`img/logo.png`", hosted);
  await click(page.link("img/logo.png"));
  await until(() => /25/.test(dialog()!.textContent!), "the limit shows");
  assert.ok(!dialog()!.querySelector('img[src^="blob:"]'));
  await page.unmount();
});

void test("the menu has the actions that work in this place", async () => {
  const paths = ["Copy relative path", "Copy full path"];
  for (const [name, repo, desktop, want] of [
    ["web", hosted, undefined, ["Download", ...paths]],
    ["web, local files", local, undefined, ["Download", ...paths]],
    ["Mac, hosted", hosted, mac, ["Download", "Copy file", ...paths]],
    ["Mac, local", local, mac, ["Open in default app", "Download", "Copy file", ...paths]],
  ] as const) {
    if (desktop) window.skynetDesktop = desktop;
    const page = await chat("`src/a.py`", repo, { folder: repo === local ? FOLDER : null });
    await fire(page.link("src/a.py"), "contextmenu");
    assert.deepEqual(labels(), want, name);
    await choose("Copy relative path");
    await fire(page.link("src/a.py"), "contextmenu");
    await choose("Copy full path");
    assert.deepEqual(copied.splice(0), [
      "src/a.py",
      repo === local ? `${FOLDER}/src/a.py` : "o/r/src/a.py",
    ]);
    await page.unmount();
    delete window.skynetDesktop;
  }
});

void test("the menu opens from the keyboard", async () => {
  const page = await chat("`src/a.py`", hosted);
  const link = page.link("src/a.py");
  link.focus();
  await React.act(async () => {
    link.dispatchEvent(
      new KeyboardEvent("keydown", { key: "F10", shiftKey: true, bubbles: true, cancelable: true }),
    );
  });
  await flush();
  assert.ok(labels().includes("Download"));
  await page.unmount();
});

void test("only the full path of an outside file can be copied", async () => {
  window.skynetDesktop = mac;
  const page = await chat("`/etc/app.conf`", local, { folder: FOLDER });
  await fire(page.link("/etc/app.conf"), "contextmenu");
  const on = items().filter((el) => !el.hasAttribute("data-disabled"));
  assert.deepEqual(
    on.map((el) => el.textContent!.trim()),
    ["Copy full path"],
  );
  await page.unmount();
});

void test("Copy file sends a local file by path and a hosted one by its bytes", async () => {
  window.skynetDesktop = mac;
  let page = await chat("`src/a.py`", local, { folder: FOLDER });
  await fire(page.link("src/a.py"), "contextmenu");
  await choose("Copy file");
  assert.deepEqual(calls, [["copy", FOLDER, "src/a.py"]]);
  assert.deepEqual(fetches, []);
  await page.unmount();
  calls.length = 0;

  page = await chat("`src/a.py`", hosted);
  await fire(page.link("src/a.py"), "contextmenu");
  await choose("Copy file");
  assert.deepEqual(calls, [["received", "a.py", "bytes"]]);
  assert.match(fetches[0]!, /\/connectors\/github\/raw\?repo=o%2Fr&ref=main&path=src%2Fa\.py$/);
  await page.unmount();
});

void test("Copy file and Download give the draft's own text for a changed file", async () => {
  window.skynetDesktop = mac;
  const page = await chat("`src/run.py`", local, { folder: FOLDER });
  await fire(page.link("src/run.py"), "contextmenu");
  await choose("Copy file");
  assert.deepEqual(calls, [["received", "run.py", "go = 1\n"]]);
  await fire(page.link("src/run.py"), "contextmenu");
  await choose("Download");
  assert.equal(saved[0]?.name, "run.py");
  assert.equal(await saved[0]!.blob.text(), "go = 1\n");
  assert.deepEqual(fetches, []);
  await page.unmount();
});

void test("Cancel stops a copy, and nothing reaches the clipboard", async () => {
  window.skynetDesktop = mac;
  let aborted = false;
  answer = (signal) =>
    new Promise((_, reject) =>
      signal!.addEventListener("abort", () => {
        aborted = true;
        reject(new DOMException("stop", "AbortError"));
      }),
    );
  const page = await chat("`src/a.py`", hosted);
  await fire(page.link("src/a.py"), "contextmenu");
  await choose("Copy file");
  const cancel = [...document.querySelectorAll<HTMLElement>(".Toastify button")].find(
    (el) => el.textContent === "Cancel",
  );
  assert.ok(cancel, toasts());
  await click(cancel);
  assert.ok(aborted);
  assert.deepEqual(calls, []);
  await page.unmount();
});

void test("a too large file is refused with the limit", async () => {
  window.skynetDesktop = mac;
  answer = async () => new Response("", { status: 413 });
  const page = await chat("`data/huge.csv`", hosted);
  await fire(page.link("data/huge.csv"), "contextmenu");
  await choose("Copy file");
  await until(() => /25/.test(toasts()), "the limit shows");
  assert.deepEqual(calls, []);
  await page.unmount();
});

void test("a browser copies an image as an image, never as a file", async () => {
  (globalThis as { ClipboardItem?: unknown }).ClipboardItem = FakeClipboardItem;
  const page = await chat("`img/logo.png` `data/raw.bin`", hosted);
  await fire(page.link("data/raw.bin"), "contextmenu");
  assert.ok(!labels().some((l) => /copy (file|image)/i.test(l)), labels().join());
  await choose("Copy relative path");
  await fire(page.link("img/logo.png"), "contextmenu");
  await choose("Copy image");
  assert.deepEqual(copiedImages, ["image/png:5"]);
  await page.unmount();
});

void test("on the Mac, Cmd-click shows the file in Finder, and an ignored file still opens", async () => {
  window.skynetDesktop = mac;
  const page = await chat("`src/a.py` `build/out.html`", local, { folder: FOLDER });
  await click(page.link("src/a.py"), { metaKey: true });
  await click(page.link("build/out.html"));
  assert.deepEqual(calls, [
    ["open", FOLDER, "src/a.py", true],
    ["open", FOLDER, "build/out.html", false],
  ]);
  assert.ok(!dialog(), "no dialog");
  await page.unmount();
});

void test("a double-click selects a whole inline snippet only when the setting is on", async () => {
  const page = await chat(
    "Run `npm run build` now, see `src/a.py`.\n\n```\nblock code\n```",
    hosted,
  );
  const snippet = [...page.container.querySelectorAll(".md-root code")].find(
    (el) => el.textContent === "npm run build",
  )!;
  const selection = () => window.getSelection()!.toString();
  window.getSelection()!.removeAllRanges();
  await fire(snippet, "dblclick");
  assert.equal(selection(), "");
  setDevicePrefs({ selectInlineCode: true });
  await fire(snippet, "dblclick");
  assert.equal(selection(), "npm run build");
  window.getSelection()!.removeAllRanges();
  await fire(
    page.container.querySelector(".md-root pre code") ?? snippet.ownerDocument.body,
    "dblclick",
  );
  await fire(page.link("src/a.py"), "dblclick");
  assert.equal(selection(), "", "a code block and a file link keep the browser's selection");
  await page.unmount();
});

void test("on the web, a modifier click on a file link stays the browser's own", async () => {
  setDevicePrefs({ fileLinkTarget: "dialog" });
  const page = await chat("Read [the plan](docs/plan.md).", hosted);
  const event = await click(page.link("the plan"), { metaKey: true });
  assert.ok(!event.defaultPrevented);
  assert.ok(!dialog(), "no dialog");
  await page.unmount();
});

void test("a chat with only attached files opens and downloads their text", async () => {
  const page = await chat("`out/notes.txt` `src/none.py`", null, {
    messages: [
      {
        role: "user",
        content: joinPastes({ text: "", pastes: [], files: [{ name: "notes.txt", text: "hi" }] }),
      },
    ],
  });
  assert.equal(page.link("src/none.py"), undefined, "a file that nothing holds is not a link");
  await fire(page.link("out/notes.txt"), "contextmenu");
  await choose("Download");
  assert.equal(await saved[0]!.blob.text(), "hi");
  await click(page.link("out/notes.txt"));
  await until(() => dialog()?.textContent?.includes("hi"), "the attached text shows");
  await page.unmount();
});
