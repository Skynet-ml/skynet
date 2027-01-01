/*
 * Mounts the sidebar chat list in jsdom (SKY-1021).
 * conversation-list.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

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
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  FocusEvent: dom.window.FocusEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  // A drag of a row moves it with the frames of the browser.
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  // The provider icons need these when they load.
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real list still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { ConversationList } = await import("./ConversationDrawer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { toast } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { SIDEBAR_ROW_CLASS } = await import("@/shared/ui/sidebar-row");

after(() => dom.window.close());

const NOW = new Date().toISOString();
const ROWS = [
  { id: "a", title: "Tune the ranking prompt", pinned: false, updatedAt: NOW },
  { id: "b", title: "Fix the flaky metric", pinned: false, updatedAt: NOW },
];

/** Mount the list with two chats; `show` renders it again with other rows. */
async function mount(busyIds: ReadonlySet<string> = new Set()) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const noop = () => {};
  const renames: Array<[string, string]> = [];
  const reads: Array<[string, boolean]> = [];
  const forks: string[] = [];
  const deletes: string[] = [];
  const titles: string[] = [];
  const archives: string[] = [];
  const show = (rows: typeof ROWS, loading = false, hideWorkspace = false) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <ConversationList
            conversations={rows as never}
            loading={loading}
            hideWorkspace={hideWorkspace}
            activeId={null}
            unreadIds={new Set()}
            busyIds={busyIds}
            onPick={noop}
            onRename={(id: string, title: string) => renames.push([id, title])}
            onToggleRead={(id: string, read: boolean) => reads.push([id, read])}
            onFork={(id: string) => forks.push(id)}
            onTogglePin={noop}
            onRegenerateTitle={(id: string) => titles.push(id)}
            onArchive={(id: string) => archives.push(id)}
            onDelete={(id: string) => deletes.push(id)}
          />
        </LocaleProvider>,
      ),
    );
  await show(ROWS);
  return { container, root, show, renames, reads, forks, deletes, titles, archives };
}

/** Open row `index`'s menu and pick the action named `label`. */
async function pickAction(container: Element, index: number, label: string) {
  await click(container.querySelectorAll('button[aria-label="More actions"]')[index]!);
  const item = [...document.querySelectorAll("button")].find((b) => b.textContent === label);
  assert.ok(item, document.body.innerHTML);
  await click(item);
}

const renameInput = () =>
  document.querySelector<HTMLInputElement>('input[aria-label="Rename chat"]');
/** True when a dialog that shows `text` is open. */
const dialogShows = (text: string) =>
  [...document.querySelectorAll('[role="dialog"]')].some((d) => d.textContent?.includes(text));

/** Click `el` inside act. */
async function click(el: Element) {
  await React.act(async () => {
    (el as HTMLElement).click();
  });
}

/** Type `value` into the rename field. */
async function typeTitle(value: string) {
  await React.act(async () => {
    const input = renameInput()!;
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    set.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

/** Press `key` in the rename field. */
async function press(key: string) {
  await React.act(async () => {
    renameInput()!.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
    );
  });
}

void test("a chat row has the box of an optimization row, and Pin is only in its menu", async () => {
  const { container, root } = await mount();
  assert.equal(container.querySelector('button[aria-label="Pin"]'), null);
  const box = container.querySelector("li > div")!.className.split(/\s+/);
  for (const cls of SIDEBAR_ROW_CLASS.split(" ")) {
    assert.ok(box.includes(cls), `missing ${cls}`);
  }
  await click(container.querySelectorAll('button[aria-label="More actions"]')[0]!);
  assert.ok([...document.querySelectorAll("button")].some((b) => b.textContent === "Pin"));
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a chat row shows the state of the pull request that the chat links to", async () => {
  const { container, root, show } = await mount();
  assert.equal(container.querySelector('[title*="ull request"]'), null);
  const pull = { number: 7, title: "Fix the bug", state: "open", others: 0, layers: null };
  const label = () => container.querySelector('[title*="ull request"]')?.getAttribute("title");
  await show([{ ...ROWS[0]!, pull } as never, ROWS[1]!]);
  assert.equal(label(), "Pull request #7, Open: Fix the bug");
  await show([{ ...ROWS[0]!, pull: { ...pull, title: null, state: "merged", others: 2 } } as never]);
  assert.equal(label(), "Pull request #7, Merged, 2 more linked");
  await show([{ ...ROWS[0]!, pull: { ...pull, state: "draft", others: 1, layers: 3 } } as never]);
  assert.equal(label(), "Stack of 3 pull requests, Draft");
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a chat row shows the pull request of the chat's branch while the chat links to none", async () => {
  const url = "https://example.test/o/r/pull/9";
  const asked: unknown[] = [];
  const before = globalThis.fetch;
  (dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/engine/status")) return Response.json({ state: "ready" });
    if (!String(input).endsWith("/pullReviews/summary")) return Response.json({});
    asked.push((JSON.parse(String(init?.body)) as { args: unknown }).args);
    return Response.json({ result: { repository: "o/r", number: 9, title: "From the branch", state: "draft" } });
  }) as typeof fetch;
  const { container, root, show } = await mount();
  const label = () => container.querySelector('[title*="ull request"]')?.getAttribute("title");
  await show([{ ...ROWS[0]!, branchPull: url } as never, ROWS[1]!]);
  await React.act(() => new Promise<void>((done) => setTimeout(done, 50)));
  assert.equal(label(), "Pull request #9, Draft: From the branch");
  assert.deepEqual(asked, [[url, "a"]]);
  const pull = { number: 7, title: "Linked", state: "open", others: 0, layers: null };
  await show([{ ...ROWS[0]!, pull } as never, ROWS[1]!]);
  assert.equal(label(), "Pull request #7, Open: Linked");
  await React.act(async () => root.unmount());
  container.remove();
  globalThis.fetch = before;
  delete (dom.window as unknown as { __APP_ENV__?: unknown }).__APP_ENV__;
});

void test("the terminals, issues, agent and pull request of a chat stand where the layout puts them", async () => {
  const { container, root, show } = await mount();
  const row = {
    ...ROWS[0]!,
    runningTerminals: 2,
    issues: [
      { key: "ENG-7", title: "Slow start" },
      { key: "ENG-9", title: "Wrong color" },
    ],
    account: "claudeAgent",
    pull: { number: 7, title: null, state: "open", others: 0, layers: null },
  };
  const names = (line: Element) =>
    [...line.querySelectorAll('[role="img"]')].map((mark) => mark.getAttribute("aria-label"));
  const lines = (at = 0) => [
    ...container.querySelectorAll("li button[class*=pe-9]")[at]!.lastElementChild!.children,
  ];
  const pull = "Pull request #7, Open";
  try {
    await show([row, ROWS[1]!] as never);
    assert.deepEqual(lines().map(names), [[pull]], "the default row");
    await React.act(async () =>
      setDevicePrefs({
        chatRowLayout: "pull:hidden,terminals:beside,agent:below,issues:below",
      }),
    );
    assert.deepEqual(lines().map(names), [
      ["Programs run in 2 terminals"],
      ["Agent: Claude Code", "Linked issues: ENG-7 Slow start, ENG-9 Wrong color"],
    ]);
    assert.match(lines()[1]!.textContent!, /ENG-7\+1/);
    assert.equal(lines(1).length, 1, "a chat without these facts has no second line");
    assert.deepEqual(names(lines(1)[0]!), []);
  } finally {
    setDevicePrefs({ chatRowLayout: "" });
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a chat row counts the running subagents and shows the earlier agents in gray, the oldest first", async () => {
  const { container, root, show } = await mount();
  const marks = () =>
    [...container.querySelectorAll("li")[0]!.querySelectorAll('button[class*=pe-9] [role="img"]')];
  const names = () => marks().map((mark) => mark.getAttribute("aria-label"));
  const gray = () => marks().at(-1)!.querySelectorAll(".grayscale").length;
  const row = { ...ROWS[0]!, account: "claudeAgent" };
  try {
    await React.act(async () =>
      setDevicePrefs({ chatRowLayout: "pull:hidden,subagents:below,agent:below" }),
    );
    await show([
      { ...row, runningSubagents: 1, earlierAccounts: ["opencode", "codex"] },
    ] as never);
    assert.deepEqual(names(), ["1 subagent runs", "Agent: Claude Code. Before: OpenCode, Codex"]);
    assert.equal(marks()[0]!.textContent, "1");
    assert.equal(gray(), 2);
    assert.equal(marks()[1]!.lastElementChild!.classList.contains("grayscale"), false);
    await show([
      { ...row, runningSubagents: 3, earlierAccounts: ["codex", "claudeAgent-work"] },
    ] as never);
    assert.deepEqual(names(), ["3 subagents run", "Agent: Claude Code. Before: Codex"]);
    assert.equal(gray(), 1, "another account of the same CLI adds no logo");
    await show([row] as never);
    assert.deepEqual(names(), ["Agent: Claude Code"]);
    assert.equal(gray(), 0);
    await React.act(async () => setDevicePrefs({ chatRowLayout: "" }));
    await show([{ ...row, runningSubagents: 3, earlierAccounts: ["codex"] }] as never);
    assert.deepEqual(names(), [], "both are off until the user or a theme shows them");
  } finally {
    setDevicePrefs({ chatRowLayout: "" });
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a live mark holds the row's end and gives way to the menu on hover; on touch it leads the title", async () => {
  const { container, root } = await mount(new Set([ROWS[0]!.id]));
  const row = container.querySelectorAll("li")[0]!;
  const marks = [...row.querySelectorAll('[role="img"]')];
  assert.equal(marks.length, 2);
  // Touch always shows the menu at the row's end, so there the mark leads the title.
  const title = row.querySelector("button")!;
  const [lead, end] = marks as [Element, Element];
  assert.equal(title.firstElementChild?.contains(lead), true);
  const leadClass = lead.parentElement!.className.split(/\s+/);
  assert.ok(leadClass.includes("hidden") && leadClass.includes("any-pointer-coarse:inline-flex"));
  const slot = end.parentElement!;
  const slotClass = slot.className.split(/\s+/);
  assert.ok(slotClass.includes("absolute") && slotClass.includes("end-1"));
  assert.ok(slotClass.includes("group-hover/row:opacity-0"));
  assert.ok(
    slotClass.includes("any-pointer-coarse:opacity-0") ||
      slotClass.includes("any-pointer-coarse:hidden"),
    slot.className,
  );
  assert.equal(title.contains(end), false);
  const menu = row.querySelector('button[aria-label="More actions"]')!.className.split(/\s+/);
  assert.ok(menu.includes("opacity-0") && menu.includes("group-hover/row:opacity-100"));
  assert.equal(container.querySelectorAll("li")[1]!.querySelectorAll('[role="img"]').length, 0);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("rename opens a field in that chat's row, with the full title selected", async () => {
  const { container, root } = await mount();
  for (const [index, title] of [
    [0, "Tune the ranking prompt"],
    [1, "Fix the flaky metric"],
  ] as const) {
    await pickAction(container, index, "Rename chat");
    const input = renameInput();
    assert.ok(input, document.body.innerHTML);
    assert.equal(document.querySelector('[role="dialog"]'), null);
    assert.equal(input.closest("li"), container.querySelectorAll("li")[index]);
    assert.equal(input.value, title);
    assert.deepEqual([input.selectionStart, input.selectionEnd], [0, title.length]);
    await press("Escape");
    assert.equal(renameInput(), null);
  }
  await React.act(async () => root.unmount());
  container.remove();
});

void test("Enter saves the trimmed title one time, and Escape or no change saves nothing", async () => {
  const { container, root, renames } = await mount();
  await pickAction(container, 0, "Rename chat");
  await typeTitle("  New name  ");
  await press("Enter");
  assert.equal(renameInput(), null);
  assert.deepEqual(renames, [["a", "New name"]]);

  await pickAction(container, 1, "Rename chat");
  await typeTitle("Half typed");
  await press("Escape");
  await pickAction(container, 1, "Rename chat");
  assert.equal(renameInput()!.value, "Fix the flaky metric");
  await press("Enter");
  await pickAction(container, 1, "Rename chat");
  await typeTitle("   ");
  await press("Enter");
  assert.deepEqual(renames, [["a", "New name"]]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a chat that leaves the list closes its rename field and its delete dialog", async () => {
  const { container, root, show } = await mount();
  await pickAction(container, 0, "Rename chat");
  assert.ok(renameInput());
  await show(ROWS.slice(1));
  assert.equal(renameInput(), null);
  await show(ROWS);
  assert.equal(renameInput(), null);

  await pickAction(container, 0, "Delete");
  assert.ok(dialogShows("Delete chat?"), document.body.innerHTML);
  await show([], true);
  assert.equal(dialogShows("Delete chat?"), false);
  await show(ROWS);
  assert.equal(dialogShows("Delete chat?"), false);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a new title shows part by part, then as plain text; the first title does not", async () => {
  const { container, root, show } = await mount();
  assert.equal(container.querySelector(".title-reveal"), null);
  await show([{ ...ROWS[0]!, title: "Ranking" }, ROWS[1]!]);
  // The old title fades out first, then the new one shows part by part.
  assert.ok(container.querySelector(".title-swap[data-out]"), container.innerHTML);
  assert.equal(container.querySelector(".title-reveal"), null);
  await React.act(async () => new Promise((r) => setTimeout(r, 250)));
  const reveal = container.querySelector(".title-reveal");
  assert.ok(reveal, container.innerHTML);
  assert.equal(reveal.children.length, 7);
  assert.equal(reveal.textContent, "Ranking");
  await React.act(async () => new Promise((r) => setTimeout(r, 400)));
  assert.equal(container.querySelector(".title-reveal"), null);
  assert.equal(container.querySelector(".title-swap[data-out]"), null);
  assert.ok(container.textContent!.includes("Ranking"));
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a new Hindi title shows word by word, so its letters keep their shape", async () => {
  const { container, root, show } = await mount();
  await show([{ ...ROWS[0]!, title: "चैट शीर्षक" }, ROWS[1]!]);
  await React.act(async () => new Promise((r) => setTimeout(r, 250)));
  const reveal = container.querySelector(".title-reveal");
  assert.ok(reveal, container.innerHTML);
  assert.deepEqual(
    [...reveal.children].map((part) => part.textContent),
    ["चैट", " ", "शीर्षक"],
  );
  await React.act(async () => root.unmount());
  container.remove();
});

void test("with reduced motion a new title shows at once, with no fade", async () => {
  const win = dom.window as unknown as { matchMedia?: (query: string) => { matches: boolean } };
  win.matchMedia = (query) => ({ matches: query === "(prefers-reduced-motion: reduce)" });
  try {
    const { container, root, show } = await mount();
    await show([{ ...ROWS[0]!, title: "Ranking" }, ROWS[1]!]);
    assert.equal(container.querySelector(".title-swap[data-out]"), null);
    assert.equal(container.querySelector(".title-reveal"), null);
    assert.ok(container.textContent!.includes("Ranking"));
    await React.act(async () => root.unmount());
    container.remove();
  } finally {
    delete win.matchMedia;
  }
});

void test("the title that comes back after a rename shows part by part when it is new", async () => {
  const { container, root, show } = await mount();
  await pickAction(container, 0, "Rename chat");
  // The store sets the new title while the field still has the place of the title.
  await show([{ ...ROWS[0]!, title: "New name" }, ROWS[1]!]);
  await press("Escape");
  // The row mounts again with the new name and writes it in at once, with no blank fade-out.
  assert.equal(container.querySelector(".title-swap[data-out]"), null);
  assert.equal(container.querySelector(".title-reveal")?.textContent, "New name");
  await pickAction(container, 1, "Rename chat");
  await press("Escape");
  assert.equal(container.querySelectorAll(".title-reveal").length, 1);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("Mark as unread in a row's menu marks that chat unread", async () => {
  const { container, root, reads } = await mount();
  await pickAction(container, 1, "Mark as unread");
  assert.deepEqual(reads, [["b", false]]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a working chat cannot change its read state", async () => {
  const { container, root } = await mount(new Set(["b"]));
  await click(container.querySelectorAll('button[aria-label="More actions"]')[1]!);
  const item = [...document.querySelectorAll("button")].find(
    (b) => b.textContent === "Mark as unread",
  );
  assert.equal(item?.disabled, true);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a row's menu lists its actions, then Archive and Delete after a line", async () => {
  const { container, root } = await mount();
  await click(container.querySelectorAll('button[aria-label="More actions"]')[0]!);
  const menu = document.querySelector('[role="dialog"]')!;
  const items = [...menu.querySelectorAll('button, [role="separator"]')].map((el) =>
    el.getAttribute("role") === "separator" ? "---" : el.textContent,
  );
  assert.deepEqual(items, [
    "Pin",
    "Mark as unread",
    "Rename chat",
    msg("sidebar.chats.regenerate_title"),
    "Fork",
    msg("sidebar.chats.copy_link"),
    "---",
    msg("sidebar.chats.archive"),
    "Delete",
  ]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("Fork in a row's menu forks that chat and closes the menu", async () => {
  const { container, root, forks } = await mount();
  await pickAction(container, 1, "Fork");
  assert.deepEqual(forks, ["b"]);
  assert.equal(
    [...document.querySelectorAll("button")].some((b) => b.textContent === "Fork"),
    false,
  );
  await React.act(async () => root.unmount());
  container.remove();
});

void test("Regenerate title and Archive in a row's menu act on that chat, with no question", async () => {
  const { container, root, titles, archives } = await mount();
  await pickAction(container, 1, msg("sidebar.chats.regenerate_title"));
  await pickAction(container, 1, msg("sidebar.chats.archive"));
  assert.deepEqual([titles, archives], [["b"], ["b"]]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("Copy chat link copies a full address that opens the chat", async () => {
  const copied: string[] = [];
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: async (text: string) => void copied.push(text) },
  });
  const { container, root } = await mount();
  try {
    await pickAction(container, 1, msg("sidebar.chats.copy_link"));
    assert.deepEqual(copied, ["https://example.test/chat?chat=b"]);
  } finally {
    Reflect.deleteProperty(navigator, "clipboard");
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("Open in Finder shows an error only when the folder does not open", async () => {
  const path = "/tmp/gone";
  const errors: unknown[] = [];
  const realError = toast.error;
  toast.error = ((content: unknown) => {
    errors.push(content);
    return "";
  }) as typeof toast.error;
  let reveal = async () => true;
  // Finder is the label on a Mac only, and the jsdom user agent names no Mac.
  Object.defineProperty(navigator, "userAgent", { configurable: true, value: "Macintosh" });
  Object.assign(window, { skynetDesktop: { revealFolder: () => reveal() } });
  const { container, root, show } = await mount();
  try {
    await show([
      { ...ROWS[0]!, workspace: { provider: "local", repository: "gone", path } },
    ] as never);
    await pickAction(container, 0, "Open in Finder");
    assert.deepEqual(errors, []);
    reveal = async () => false;
    await pickAction(container, 0, "Open in Finder");
    assert.deepEqual(errors, [`Could not open ${path}`]);
    reveal = () => Promise.reject(new Error("no handler"));
    await pickAction(container, 0, "Open in Finder");
    assert.deepEqual(errors, [`Could not open ${path}`, `Could not open ${path}`]);
  } finally {
    toast.error = realError;
    Reflect.deleteProperty(navigator, "userAgent");
    Reflect.deleteProperty(window, "skynetDesktop");
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("off a Mac, the folder action says Show in folder and opens the chat's folder", async () => {
  const opened: string[] = [];
  Object.defineProperty(navigator, "userAgent", { configurable: true, value: "Windows NT 10.0" });
  Object.assign(window, {
    skynetDesktop: { revealFolder: async (path: string) => opened.push(path) > 0 },
  });
  const { container, root, show } = await mount();
  try {
    const workspace = { provider: "local", repository: "app", path: "/tmp/app" };
    await show([{ ...ROWS[0]!, workspace }] as never);
    await pickAction(container, 0, "Show in folder");
    assert.deepEqual(opened, ["/tmp/app"]);
  } finally {
    Reflect.deleteProperty(navigator, "userAgent");
    Reflect.deleteProperty(window, "skynetDesktop");
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a local chat's menu opens its folder in an editor and in Finder", async () => {
  const calls: unknown[][] = [];
  const list = {
    editors: [
      { id: "vscode", label: "VS Code" },
      { id: "zed", label: "Zed" },
    ],
    chosen: "zed" as string | null,
  };
  Object.defineProperty(navigator, "userAgent", { configurable: true, value: "Macintosh" });
  Object.assign(window, {
    skynetDesktop: {
      listEditors: async () => list,
      openInEditor: async (...args: unknown[]) => calls.push(args) > 0,
      revealFolder: async (path: string) => calls.push([path]) > 0,
    },
  });
  const { container, root, show } = await mount();
  try {
    const workspace = { provider: "local", repository: "app", path: "/tmp/app" };
    await show([{ ...ROWS[0]!, workspace }] as never);
    // The first menu reads the editors.
    await pickAction(container, 0, "Show in Finder");
    await pickAction(container, 0, "Open in Zed");
    assert.deepEqual(calls.splice(0), [["/tmp/app"], ["/tmp/app", null, null, "zed"]]);

    await click(container.querySelector('button[aria-label="More actions"]')!);
    const more = [...document.querySelectorAll("button")].find(
      (b) => b.textContent === "Open in another editor",
    );
    assert.ok(more, document.body.innerHTML);
    await React.act(async () => {
      more.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      );
    });
    const other = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
      (item) => item.textContent === "VS Code",
    );
    assert.ok(other, document.body.innerHTML);
    await click(other);
    assert.deepEqual(calls.splice(0), [["/tmp/app", null, null, "vscode"]]);
    assert.ok(!document.body.textContent!.includes("Show in Finder"), "the menu closes");

    Object.assign(list, { editors: [], chosen: null });
    await click(container.querySelector('button[aria-label="More actions"]')!);
    const none = [...document.querySelectorAll("button")].find(
      (b) => b.textContent === "No editor found on this computer",
    );
    assert.ok(none?.disabled, document.body.innerHTML);
  } finally {
    Reflect.deleteProperty(navigator, "userAgent");
    Reflect.deleteProperty(window, "skynetDesktop");
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("Delete in a row's menu asks first, and deletes nothing before the answer", async () => {
  const { container, root, deletes } = await mount();
  await pickAction(container, 0, "Delete");
  assert.ok(dialogShows("Delete chat?"), document.body.innerHTML);
  assert.deepEqual(deletes, []);
  const confirm = [...document.querySelectorAll('[role="dialog"] button')].find(
    (b) => b.textContent === "Delete",
  );
  assert.ok(confirm, document.body.innerHTML);
  await click(confirm);
  assert.deepEqual(deletes, ["a"]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("in the installed app, Delete follows the choice to ask, and asks when the choice cannot be read", async () => {
  const env = window as unknown as { __APP_ENV__?: unknown; skynetDesktop?: unknown };
  const before = env.__APP_ENV__;
  env.__APP_ENV__ = { apiUrl: "https://api.example.test", localMode: true };
  let ask = true;
  let unreadable = false;
  env.skynetDesktop = {
    behaviour: { get: async () => (unreadable ? null : { askBeforeDelete: ask }) },
  };
  const { container, root, deletes } = await mount();
  const settle = () => React.act(async () => new Promise<void>((done) => setTimeout(done, 20)));
  const question = msg("desktop_behaviour.delete_title", { title: "Tune the ranking prompt" });
  const press = (label: string) =>
    click([...document.querySelectorAll('[role="dialog"] button')].find((b) => b.textContent === label)!);
  try {
    await pickAction(container, 0, "Delete");
    await settle();
    assert.ok(dialogShows(question), document.body.innerHTML);
    await press(msg("desktop_behaviour.cancel"));
    await settle();
    assert.deepEqual(deletes, []);

    unreadable = true;
    await pickAction(container, 0, "Delete");
    await settle();
    assert.deepEqual(deletes, []);
    await press(msg("desktop_behaviour.delete_confirm"));
    await settle();
    assert.deepEqual(deletes, ["a"]);

    unreadable = false;
    ask = false;
    await pickAction(container, 1, "Delete");
    await settle();
    assert.deepEqual(deletes, ["a", "b"], "with the question off, the chat goes at once");
  } finally {
    env.__APP_ENV__ = before;
    delete env.skynetDesktop;
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a row in a repository group does not repeat the repository's name", async () => {
  const { container, root, show } = await mount();
  const rows = [
    { ...ROWS[0]!, workspace: { provider: "github", repository: "acme/ranker", path: null } },
  ] as never;
  await show(rows, false, true);
  const row = container.querySelector("li")!;
  assert.equal(row.querySelector('[title="acme/ranker"]'), null);
  assert.ok(!row.textContent!.includes("ranker"));
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a row shows its repository's short name, with the full name as its tip; a row without one shows none", async () => {
  setDevicePrefs({ chatRowLayout: "project:beside" });
  const { container, root, show } = await mount();
  await show([
    { ...ROWS[0]!, workspace: { provider: "github", repository: "acme/ranker", path: null } },
    { ...ROWS[1]!, workspace: null },
  ] as never);
  const [bound, unbound] = [...container.querySelectorAll("li")];
  const tag = bound!.querySelector('[title="acme/ranker"]');
  assert.ok(tag, bound!.innerHTML);
  assert.equal(tag.textContent, "ranker");
  assert.equal(unbound!.querySelector('[title="acme/ranker"]'), null);
  assert.ok(!unbound!.textContent!.includes("ranker"));
  const box = bound!.querySelector("div")!.className.split(/\s+/);
  for (const cls of SIDEBAR_ROW_CLASS.split(" ")) {
    assert.ok(box.includes(cls), `missing ${cls}`);
  }
  await React.act(async () => root.unmount());
  container.remove();
  setDevicePrefs({ chatRowLayout: "" });
});

void test("a row title fades at the end of its own direction, and a fitting title has no tip", async () => {
  const { container, root } = await mount();
  const text = [...container.querySelectorAll("li span")].find(
    (el) => el.textContent === "Tune the ranking prompt" && el.classList.contains("inline-block"),
  )!;
  const box = text.parentElement!;
  // jsdom does no layout, so only the class names show which direction selects the fade.
  assert.equal(box.getAttribute("dir"), "auto");
  const classes = box.className.split(/\s+/);
  assert.ok(
    classes.includes(
      "[&:dir(rtl)]:[mask-image:linear-gradient(to_left,#000_calc(100%-2em),transparent)]",
    ),
    box.className,
  );
  assert.ok(classes.includes("[&:dir(rtl)]:[mask-position:right]"), box.className);
  assert.ok(!classes.some((cls) => cls.startsWith("rtl:")), box.className);
  assert.equal(box.parentElement!.getAttribute("title"), null);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a clipped row title shows the full title as its tip", async () => {
  const proto = dom.window.HTMLElement.prototype;
  const width = Object.getOwnPropertyDescriptor(proto, "offsetWidth");
  Object.defineProperty(proto, "offsetWidth", { configurable: true, get: () => 500 });
  Object.assign(globalThis, {
    ResizeObserver: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  try {
    const { container, root } = await mount();
    const tip = container.querySelector('li [title="Tune the ranking prompt"]');
    assert.ok(tip, container.innerHTML);
    assert.ok(tip.className.includes("flex-1"), tip.className);
    await React.act(async () => root.unmount());
    container.remove();
  } finally {
    if (width) Object.defineProperty(proto, "offsetWidth", width);
    else delete (proto as unknown as { offsetWidth?: number }).offsetWidth;
    delete (globalThis as { ResizeObserver?: unknown }).ResizeObserver;
  }
});

void test("a quiet dot marks a chat with background work, and a real status takes its place", async () => {
  const { container, root, show } = await mount();
  const marks = () => [...container.querySelectorAll('[role="img"]')].map((m) => m.getAttribute("aria-label"));
  assert.ok(!marks().includes("Background tasks running"));
  const rows = [{ ...ROWS[0]!, backgroundRunning: 2 }, ROWS[1]!];
  await show(rows);
  assert.ok(marks().includes("Background tasks running"));
  await React.act(async () => root.unmount());
  container.remove();

  const busy = await mount(new Set(["a"]));
  await busy.show(rows);
  const label = [...busy.container.querySelectorAll('[role="img"]')].map((m) => m.getAttribute("aria-label"));
  assert.ok(!label.includes("Background tasks running"));
  await React.act(async () => busy.root.unmount());
  busy.container.remove();
});

void test("a chat with a schedule has a mark, and one that needs the user says so", async () => {
  const { container, root, show } = await mount();
  const catalog = buildActiveCatalog("en");
  const marks = () =>
    [...container.querySelectorAll("li")].map((row) =>
      (["sidebar.automated", "chat_schedule.mark_needs_user"] as const).filter((key) =>
        row.querySelector(`[aria-label="${catalog[key]}"]`),
      ),
    );
  assert.deepEqual(marks(), [[], []]);
  const rows = [
    { ...ROWS[0]!, schedule: "active" },
    { ...ROWS[1]!, schedule: "needs_user" },
  ];
  await show(rows);
  assert.deepEqual(marks(), [["sidebar.automated"], ["chat_schedule.mark_needs_user"]]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("each load of the chat's code teaches the next one", async (t) => {
  const { loadPanel } = await import("./GeneralistPanel.lazy");
  const { expectedWait } = await import("@/shared/lib/wait-estimate");
  let now = 0;
  t.mock.method(performance, "now", () => now);
  const load = (ms: number) =>
    loadPanel(async () => {
      now += ms;
      return "code";
    });
  assert.equal(await load(200), "code");
  assert.equal(expectedWait("chat-panel-code"), 200);
  await load(5000);
  await load(5000);
  assert.equal(expectedWait("chat-panel-code"), 5000);
});

void test("the chat's dock says it loads until the chat's code arrives", async (t) => {
  const { PanelLoading } = await import("./GeneralistPanel.lazy");
  const { AgentPanelDock } = await import("./AgentPanelDock");
  const { GeneralistPanelProvider } = await import("../hooks/use-panel-state");
  let now = 0;
  t.mock.timers.enable({ apis: ["setInterval"] });
  t.mock.method(performance, "now", () => now);
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  const show = (docked: boolean, loading: boolean) =>
    React.act(async () =>
      root.render(
        <GeneralistPanelProvider>
          {docked && <AgentPanelDock className="dock" />}
          {loading && <PanelLoading />}
        </GeneralistPanelProvider>,
      ),
    );
  await show(false, true);
  assert.equal(container.textContent, "", "no page shows the chat, so nothing loads in view");
  await React.act(async () => {
    now += 20_000;
    t.mock.timers.tick(20_000);
  });
  await show(true, true);
  const dock = container.querySelector(".dock")!;
  assert.ok(dock.querySelector("[data-thread-loading]"), dock.innerHTML);
  assert.equal(
    dock.querySelector('[role="progressbar"]'),
    null,
    "the time before the chat was on view does not count",
  );
  await React.act(async () => {
    now += 6000;
    t.mock.timers.tick(6000);
  });
  assert.ok(dock.querySelector('[role="progressbar"]'), dock.innerHTML);
  await show(true, false);
  assert.equal(dock.childElementCount, 0);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a row shows the facts of the layout from Settings: next to the title, on a second line, or not at all", async () => {
  const view = await mount();
  const row = {
    ...ROWS[0]!,
    pinned: true,
    workspace: { provider: "github", repository: "acme/widgets", path: null, branch: "main" },
  };
  const lines = () =>
    [...view.container.querySelector("li button")!.lastElementChild!.children].map((line) =>
      line.textContent!.replace(row.title, "").trim(),
    );
  const pinShows = () =>
    view.container.querySelector("li button")!.lastElementChild!.querySelector("svg") !== null;
  try {
    await view.show([row] as never);
    assert.deepEqual(lines(), [""], "the default row has the title only");
    assert.ok(pinShows(), "the pin shows");
    await React.act(async () =>
      setDevicePrefs({
        chatRowLayout: "place:beside,branch:below,project:below,pin:hidden,time:hidden",
      }),
    );
    assert.deepEqual(lines(), [msg("sidebar.chats.env_cloud"), "mainwidgets"]);
    assert.ok(!pinShows(), "the pin is hidden");
    await view.show([row] as never, false, true);
    assert.deepEqual(lines(), [msg("sidebar.chats.env_cloud"), "main"]);
  } finally {
    setDevicePrefs({ chatRowLayout: "" });
    React.act(() => view.root.unmount());
    view.container.remove();
  }
});

void test("the list names the row that the user moved, one time for each drag and for Alt+Down", async () => {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  const noop = () => {};
  const moves: Array<[string[], string]> = [];
  const ids = ["a", "b", "c", "d"];
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <ConversationList
          conversations={ids.map((id) => ({ ...ROWS[0]!, id, title: id })) as never}
          loading={false}
          activeId={null}
          unreadIds={new Set()}
          busyIds={new Set()}
          onReorder={(next, moved) => moves.push([next, moved])}
          onPick={noop}
          onRename={noop}
          onToggleRead={noop}
          onFork={noop}
          onTogglePin={noop}
          onRegenerateTitle={noop}
          onArchive={noop}
          onDelete={noop}
        />
      </LocaleProvider>,
    ),
  );
  const rows = () => [...container.querySelectorAll("li")];
  const shown = () => rows().map((row) => row.querySelector("button")!.textContent);
  // jsdom has no layout: each row is 30px high, at its place in the list.
  const box = dom.window.Element.prototype.getBoundingClientRect;
  dom.window.Element.prototype.getBoundingClientRect = function (this: Element) {
    const index = rows().indexOf(this as HTMLLIElement);
    return new dom.window.DOMRect(0, Math.max(index, 0) * 30, 200, index < 0 ? 120 : 30);
  };
  const point = (type: string, target: EventTarget, y: number) =>
    React.act(async () => {
      const event = new dom.window.MouseEvent(type, { bubbles: true, button: 0, clientX: 5, clientY: y });
      Object.assign(event, { isPrimary: true, pointerId: 1, pointerType: "mouse" });
      target.dispatchEvent(event);
      await new Promise((done) => setTimeout(done, 40));
    });
  try {
    await point("pointerdown", rows()[0]!.querySelector("button")!, 15);
    for (let y = 20; y <= 80; y += 5) await point("pointermove", dom.window, y);
    assert.deepEqual(shown(), ["b", "c", "a", "d"], "the rows move during the drag");
    assert.deepEqual(moves, [], "the list hears of the drag at its drop");
    await point("pointerup", dom.window, 80);
    assert.deepEqual(moves, [[["b", "c", "a", "d"], "a"]]);
    await React.act(async () => {
      rows()[0]!.querySelector("button")!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", altKey: true, bubbles: true }),
      );
    });
    assert.deepEqual(moves[1], [["b", "a", "c", "d"], "a"]);
  } finally {
    dom.window.Element.prototype.getBoundingClientRect = box;
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a link that only reads opens a chat's menu, and its changes are off", async () => {
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  const { container, root } = await mount();
  try {
    await click(container.querySelectorAll('button[aria-label="More actions"]')[0]!);
    const state = (label: string) =>
      [...document.querySelectorAll("button")].find((el) => el.textContent === label)?.disabled;
    for (const label of ["Pin", "Mark as unread", "Rename chat", "Regenerate title", "Fork", "Archive", "Delete"])
      assert.equal(state(label), true, label);
    assert.equal(state("Copy chat link"), false);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    page.__APP_ENV__ = before;
  }
});
