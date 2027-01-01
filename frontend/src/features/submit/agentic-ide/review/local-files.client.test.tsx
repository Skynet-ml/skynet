/*
 * Mounts the files view of a local chat in jsdom. local-files.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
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
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Window: dom.window.Window,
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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { ADD_TO_CHAT_EVENT, askFileSearch } = await import("@/shared/lib/file-tabs");
const { msg } = await import("@/shared/lib/messages");
const { LocalFiles } = await import("./local-files");

// jsdom has no layout, which the code editor measures.
dom.window.Range.prototype.getClientRects = () => [] as unknown as DOMRectList;

after(() => dom.window.close());

const settle = (ms = 30) =>
  React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const click = async (el: Element | null | undefined) => {
  assert.ok(el);
  React.act(() => (el as HTMLElement).click());
  await settle();
};
const type = async (text: string, ms?: number) => {
  const input = document.querySelector("input");
  assert.ok(input);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set?.call(
      input,
      text,
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle(ms);
};
const button = (text: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find((el) =>
    el.textContent?.includes(text),
  );
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "content-type": "application/json" },
  });
let unmount = () => {};
afterEach(() => unmount());

/** Show the files of a folder that holds `README.md`, `src/app.py` and a picture. */
async function mount(tree = () => json({ entries: PATHS.map((path) => ({ path })), truncated: false })) {
  const calls: URL[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "https://example.test");
    if (!url.pathname.includes("/connectors/local/")) return json({});
    calls.push(url);
    if (url.pathname.endsWith("/tree")) return tree();
    if (url.pathname.endsWith("/search"))
      return json({
        matches: [{ path: "src/app.py", line: 2, text: "  total = 1" }],
        truncated: false,
      });
    const path = url.searchParams.get("file");
    const binary = path === "logo.png";
    return json({ path, text: binary ? null : "import os\ntotal = 1\n", binary, too_large: false, missing: false });
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <LocalFiles folder="/work/shop" />
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
  };
  await settle();
  return { host, calls };
}
const PATHS = ["README.md", "logo.png", "src/app.py"];

void test("the tree opens a file to read, and adds its path to the chat", async () => {
  const { host, calls } = await mount();
  assert.equal(calls[0]?.searchParams.get("path"), "/work/shop");
  await click(button("README.md"));
  await settle(100);
  assert.equal(calls.at(-1)?.searchParams.get("file"), "README.md");
  assert.match(host.querySelector(".cm-content")?.textContent ?? "", /import os/);
  assert.equal(host.querySelector(".cm-content")?.getAttribute("contenteditable"), "false");
  const added: unknown[] = [];
  const hear = (event: Event) => added.push((event as CustomEvent).detail);
  window.addEventListener(ADD_TO_CHAT_EVENT, hear);
  await click([...host.querySelectorAll("button[aria-label]")].at(-1));
  window.removeEventListener(ADD_TO_CHAT_EVENT, hear);
  assert.deepEqual(added, ["@README.md"]);
});

void test("a file with no text says why", async () => {
  const { host } = await mount();
  await click(button("logo.png"));
  assert.equal(host.querySelector(".cm-content"), null);
  assert.ok(host.querySelector("p")?.textContent);
});

void test("the search finds names at once and texts after a pause", async () => {
  const { host, calls } = await mount();
  await type("read");
  assert.ok(button("README.md"));
  assert.equal(button("logo.png"), undefined);
  await type("total", 400);
  assert.equal(calls.filter((url) => url.pathname.endsWith("/search")).length, 1);
  await click(button("total = 1"));
  assert.equal(calls.at(-1)?.searchParams.get("file"), "src/app.py");
  assert.ok(host.querySelector("[aria-current=true]"));
});

void test("an ask for the search puts the caret in it, also when the files open after the ask", async () => {
  askFileSearch();
  const { host } = await mount();
  const search = host.querySelector("input");
  assert.ok(search && document.activeElement === search);
  search.blur();
  askFileSearch();
  await settle();
  assert.equal(document.activeElement, search);
});

void test("the quick picker finds a file of the chat's folder by loose letters, and opens it", async () => {
  const { host, calls } = await mount();
  await click(host.querySelector(`[aria-label="${msg("submit.agentic_ide.review.jump_to_file")}"]`));
  const input = document.querySelector<HTMLInputElement>('[role="dialog"] input')!;
  assert.ok(input);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, "apy");
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  const options = [...document.querySelectorAll('[role="dialog"] [role="option"]')];
  assert.equal(options.length, 1);
  React.act(
    () =>
      void input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })),
  );
  await settle();
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.equal(calls.at(-1)!.searchParams.get("file"), "src/app.py");
  assert.ok(host.textContent!.includes("total = 1"));
});

void test("a tree that does not load can load again", async () => {
  let fail = true;
  const { host } = await mount(() =>
    fail ? json({ detail: "no" }, 404) : json({ entries: [{ path: "a.txt" }], truncated: false }),
  );
  assert.ok(host.querySelector("[role=alert]"));
  fail = false;
  await click([...host.querySelectorAll("[role=alert] ~ button")][0]);
  assert.ok(button("a.txt"));
});

const { EditorView } = await import("@codemirror/view");
const { engineMsg } = await import("@/features/local-engine/files");

// While one is set, a save or a read of a file waits for it before it answers.
const gates: { save: Promise<void> | null; read: Promise<void> | null } = { save: null, read: null };
const gate = (name: keyof typeof gates) => {
  let open = () => {};
  gates[name] = new Promise((resolve) => (open = resolve));
  return () => {
    gates[name] = null;
    open();
  };
};
const level = (entries: unknown[]) => json({ result: { entries, truncated: false } });
/** Show the files of an engine chat. The disk holds the text and version of `a.txt`. */
async function mountEngine(
  disk: { text: string; revision: string },
  levels: (folder: string) => Response | Promise<Response> = () => level([]),
  chat = `chat-${disk.revision}`,
) {
  const calls: unknown[][] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return json({});
    const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
    calls.push([name, ...args]);
    if (name === "files/list" && args.length > 1) return levels(String(args[1]));
    if (name === "files/listIgnored")
      return json({ result: { paths: ["src/deep/run.log", ".env.local"], truncated: false } });
    if (name === "files/searchText") return json({ result: { matches: [], truncated: false } });
    if (name === "files/list")
      return json({
        result: {
          entries: [
            { path: "src", kind: "directory" },
            ...["a.txt", "data.bin", "logo.png", ".env"].map((path) => ({ path, kind: "file" })),
          ],
          truncated: false,
        },
      });
    if (name === "media/readFile") return json({ result: { mimeType: "image/png", base64: "AA==" } });
    if (name === "files/save") {
      const edit = args[1] as { text: string; revision: string };
      await gates.save;
      if (edit.revision !== disk.revision) return json({ code: "refused", message: "changed" }, 409);
      Object.assign(disk, { text: edit.text, revision: `${disk.revision}+` });
      return json({ result: { revision: disk.revision } });
    }
    if (args[1] === "data.bin")
      return json({ code: "refused", message: "data.bin is binary.", reason: "binary_file" }, 409);
    const now = { ...disk, size: 1, truncated: false };
    await gates.read;
    return json({ result: now });
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <LocalFiles folder="/work/shop" engineChatId={chat} />
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
  };
  await settle();
  return { host, calls };
}
const write = async (host: HTMLElement, text: string) => {
  const view = EditorView.findFromDOM(host.querySelector<HTMLElement>(".cm-editor")!)!;
  React.act(() => view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: text } }));
  await settle();
};
const label = (name: "save" | "take_disk" | "keep_mine") => button(engineMsg(`local_engine.files.${name}`));

void test("an engine chat edits a file, keeps the text while another file is open, and saves it", async () => {
  const disk = { text: "one", revision: "r1" };
  const { host, calls } = await mountEngine(disk);
  assert.equal(button(".env"), undefined);
  await click(button("a.txt"));
  await settle(100);
  assert.equal(label("save"), undefined);
  await write(host, "two");
  await click(button("logo.png"));
  assert.equal(host.querySelector("img[alt='logo.png']")?.getAttribute("src"), "data:image/png;base64,AA==");
  await click(button("a.txt"));
  await settle(100);
  assert.match(host.querySelector(".cm-content")?.textContent ?? "", /two/);
  await click(label("save"));
  assert.deepEqual(calls.at(-1), ["files/save", "chat-r1", { path: "a.txt", text: "two", revision: "r1" }]);
  assert.equal(disk.text, "two");
  assert.equal(label("save"), undefined);
  await click(button("data.bin"));
  assert.equal(host.querySelector(".cm-content"), null);
  assert.equal(host.querySelector("[role=alert]"), null);
});

void test("a paired browser edits a file only with the permission to write files", async () => {
  const page = window as unknown as { __APP_ENV__: unknown };
  const before = page.__APP_ENV__;
  try {
    for (const [scopes, editable] of [["filesystem:read terminal:operate", "false"], ["filesystem:read filesystem:write", "true"]]) {
      page.__APP_ENV__ = { localMode: true, paired: true, pairedScopes: scopes };
      const { host } = await mountEngine({ text: "one", revision: `r-${editable}` });
      await click(button("a.txt"));
      await settle(100);
      assert.equal(host.querySelector(".cm-content")?.getAttribute("contenteditable"), editable, scopes);
      unmount();
    }
  } finally {
    page.__APP_ENV__ = before;
  }
});

void test("a save never replaces the agent's newer text without a choice", async () => {
  const disk = { text: "one", revision: "q1" };
  const { host } = await mountEngine(disk);
  await click(button("a.txt"));
  await settle(100);
  await write(host, "mine");
  Object.assign(disk, { text: "agent", revision: "q2" });
  await click(label("save"));
  assert.equal(disk.text, "agent");
  assert.ok(label("take_disk"));
  await click(label("keep_mine"));
  assert.equal(disk.text, "mine");
  await write(host, "again");
  Object.assign(disk, { text: "agent 2", revision: "q3" });
  await click(label("save"));
  await click(label("take_disk"));
  // The editor holds a new value back for a moment after the last key press.
  await settle(400);
  assert.match(host.querySelector(".cm-content")?.textContent ?? "", /agent 2/);
  assert.equal(disk.text, "agent 2");
});

const folder = (path: string) => ({ path, kind: "directory", ignored: true });
const file = (path: string) => ({ path, kind: "file", ignored: true });

void test("the tree shows what Git ignores, and reads an ignored folder only when it opens", async () => {
  let broken = false;
  const { host, calls } = await mountEngine({ text: "one", revision: "i1" }, (path) => {
    if (path === "") return level([folder("build"), file("run.log"), file(".env.local"), { path: "a.txt", kind: "file" }]);
    return broken ? json({ code: "refused", message: "no" }, 409) : level([file("build/out.js")]);
  });
  const lists = () => calls.filter(([name, , path]) => name === "files/list" && path !== undefined).map((call) => call[2]);
  const ignored = msg("artifacts.local_files.ignored");
  assert.deepEqual(lists(), [""]);
  assert.equal(button("run.log")?.textContent, `run.log${ignored}`);
  assert.equal(button("a.txt")?.textContent, "a.txt");
  assert.equal(button(".env.local"), undefined);
  assert.equal(button("out.js"), undefined);
  await click(button("build"));
  assert.deepEqual(lists(), ["", "build"]);
  await click(button("out.js"));
  await settle(100);
  assert.deepEqual(calls.at(-1), ["files/read", "chat-i1", "build/out.js"]);
  broken = true;
  await click(host.querySelector(`[aria-label="${msg("artifacts.local_files.refresh")}"]`));
  assert.ok(host.textContent!.includes(msg("artifacts.local_files.ignored_failed")));
  assert.ok(button("out.js"));
});

void test("an older read of a folder never replaces a newer one", async () => {
  const answers: Array<(value: Response) => void> = [];
  const { host } = await mountEngine({ text: "one", revision: "i2" }, () => new Promise((resolve) => answers.push(resolve)));
  await click(host.querySelector(`[aria-label="${msg("artifacts.local_files.refresh")}"]`));
  answers[1]!(level([file("new.log")]));
  await settle();
  answers[0]!(level([file("old.log")]));
  await settle();
  assert.ok(button("new.log"));
  assert.equal(button("old.log"), undefined);
});

void test("the search also finds a file that Git ignores", async () => {
  const { calls } = await mountEngine({ text: "one", revision: "i3" });
  await type("run", 400);
  assert.ok(calls.some((call) => call[0] === "files/listIgnored" && call[2] === "run"));
  assert.ok(button("src/deep/run.log") ?? button("run.log"));
  assert.equal(button(".env.local"), undefined);
});

void test("a second click on a file that did not load reads it again", async () => {
  const { host } = await mount();
  const answer = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("file=") ? json({ detail: "no" }, 404) : answer(input)) as typeof fetch;
  await click(button("README.md"));
  assert.ok(host.querySelector("[role=alert]"));
  globalThis.fetch = answer;
  await click(button("README.md"));
  await settle(100);
  assert.match(host.querySelector(".cm-content")?.textContent ?? "", /import os/);
});

const text = (host: HTMLElement) => host.querySelector(".cm-content")?.textContent ?? "";

void test("the old text that the person types again during a save stays", async () => {
  const disk = { text: "one", revision: "u1" };
  const { host } = await mountEngine(disk);
  await click(button("a.txt"));
  await settle(100);
  await write(host, "two");
  await settle(400);
  const release = gate("save");
  await click(label("save"));
  await write(host, "one");
  await settle(400);
  release();
  await settle(400);
  assert.equal(disk.text, "two");
  assert.equal(text(host), "one");
  await click(label("save"));
  assert.equal(disk.text, "one");
});

void test("a read that started before a save does not put the old text back", async () => {
  const disk = { text: "one", revision: "v1" };
  const { host } = await mountEngine(disk);
  await click(button("a.txt"));
  await settle(100);
  await write(host, "two");
  const release = gate("read");
  await click(host.querySelector(`[aria-label="${msg("artifacts.local_files.refresh")}"]`));
  await click(label("save"));
  assert.equal(disk.text, "two");
  release();
  await settle(400);
  assert.equal(text(host), "two");
});

void test("a save that ends after the file opened again leaves no conflict", async () => {
  const disk = { text: "one", revision: "w1" };
  const { host } = await mountEngine(disk);
  await click(button("a.txt"));
  await settle(100);
  await write(host, "two");
  await settle(400);
  const release = gate("save");
  await click(label("save"));
  await click(button("logo.png"));
  await click(button("a.txt"));
  await settle(100);
  release();
  await settle(400);
  assert.equal(text(host), "two");
  assert.ok(!label("take_disk"));
  assert.ok(!label("save"));
});

void test("a file that opens again during its save keeps the old text that the person types", async () => {
  const disk = { text: "one", revision: "x1" };
  const { host } = await mountEngine(disk);
  await click(button("a.txt"));
  await settle(100);
  await write(host, "two");
  await settle(400);
  const release = gate("save");
  await click(label("save"));
  await click(button("logo.png"));
  await click(button("a.txt"));
  await settle(100);
  assert.ok((label("save") as HTMLButtonElement).disabled, "the same save does not start twice");
  await write(host, "one");
  await settle(400);
  release();
  await settle(400);
  assert.equal(disk.text, "two");
  assert.equal(text(host), "one");
  await click(label("save"));
  assert.equal(disk.text, "one");
});

void test("a save that ends after the person left the chat and came back shows the saved text", async () => {
  const disk = { text: "one", revision: "y1" };
  const first = await mountEngine(disk);
  await click(button("a.txt"));
  await settle(100);
  await write(first.host, "two");
  await settle(400);
  const release = gate("save");
  await click(label("save"));
  unmount();
  const { host } = await mountEngine(disk, undefined, "chat-y1");
  await click(button("a.txt"));
  await settle(100);
  release();
  await settle(400);
  assert.equal(text(host), "two");
  assert.ok(!label("save"));
  await write(host, "three");
  await settle(400);
  assert.ok(!label("take_disk"));
  await click(label("save"));
  assert.equal(disk.text, "three");
});

void test("a save that fails while another file is open keeps its reason until the text goes", async () => {
  const disk = { text: "one", revision: "z1" };
  const { host } = await mountEngine(disk);
  const answer = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (!String(input).endsWith("files/save")) return answer(input, init);
    await gates.save;
    return json({ code: "refused", message: "The disk is full." }, 409);
  }) as typeof fetch;
  await click(button("a.txt"));
  await settle(100);
  await write(host, "two");
  await settle(400);
  const release = gate("save");
  await click(label("save"));
  await click(button("logo.png"));
  release();
  await settle(100);
  assert.equal(host.querySelector("[role=alert]"), null);
  await click(button("a.txt"));
  await settle(100);
  const reason = host.querySelector("[role=alert]")?.textContent;
  assert.ok(reason);
  await click(button(engineMsg("local_engine.files.discard")));
  assert.equal(host.querySelector("[role=alert]"), null);
});
