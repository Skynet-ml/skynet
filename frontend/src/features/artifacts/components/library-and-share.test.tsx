/*
 * The UI library, sharing and the setup stage (SKY-1057) in jsdom. node --test
 * cannot load .tsx, so a jiti child runs it. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { after, afterEach, it } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

// A shared UI module reaches a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  CustomEvent: dom.window.CustomEvent,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  NodeFilter: dom.window.NodeFilter,
  Node: dom.window.Node,
  Element: dom.window.Element,
  customElements: dom.window.customElements,
  self: dom.window,
  MouseEvent: dom.window.MouseEvent,
  // The right-click menu places itself with DOMRect, which the test DOM lacks.
  DOMRect: class {
    constructor(
      public x = 0,
      public y = 0,
      public width = 0,
      public height = 0,
    ) {}
    top = 0;
    left = 0;
    right = 0;
    bottom = 0;
    toJSON() {
      return this;
    }
    static fromRect(r: { x?: number; y?: number; width?: number; height?: number } = {}) {
      return new this(r.x, r.y, r.width, r.height);
    }
  },
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
  fetch: (url: string, init?: RequestInit) => route(String(url), init ?? {}),
});
const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
dom.window.matchMedia = matchMedia as never;
Object.assign(globalThis, { matchMedia });
Object.defineProperty(dom.window.document, "hidden", { configurable: true, get: () => false });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

type Row = Record<string, unknown>;
const entry = (id: string, over: Row = {}): Row => ({
  id,
  kind: "html",
  title: `entry ${id}`,
  latest_version: 1,
  role: "owner",
  shared_by: null,
  columns: [],
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-11-01T10:00:00Z",
  ...over,
});
const received = (id: string, over: Row = {}): Row => ({
  id,
  shared_by: "owner@example.test",
  kind: "react",
  title: "Labeler",
  version_number: 2,
  update: false,
  created_at: "2026-11-01T10:00:00Z",
  ...over,
});

const summary = (id: string, over: Row = {}): Row => ({
  id,
  conversation_id: "c2",
  conversation_title: "Other chat",
  kind: "markdown",
  title: `artifact ${id}`,
  latest_version: 1,
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-11-01T10:00:00Z",
  ...over,
});

let entries: Row[] = [];
let workspace: Row[] = [];
let shares: Row[] = [];
let answers: Record<string, () => Response | Promise<Response>> = {};
let calls: Array<{ path: string; method: string; body?: unknown }> = [];
async function route(url: string, init: RequestInit): Promise<Response> {
  const method = init.method ?? "GET";
  const parsed = new URL(url, "https://example.test");
  const path = parsed.pathname + parsed.search;
  calls.push({
    path,
    method,
    body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
  });
  const answer = answers[`${method} ${parsed.pathname}`];
  if (answer) return answer();
  if (method === "GET" && parsed.pathname.endsWith("/artifact-library"))
    return Response.json(entries);
  if (method === "GET" && parsed.pathname.endsWith("/artifacts")) return Response.json(workspace);
  if (parsed.pathname.endsWith("/artifact-library/shares/received")) return Response.json(shares);
  return new Promise<Response>(() => {});
}
const called = (method: string, suffix: string) =>
  calls.filter((c) => c.method === method && c.path.endsWith(suffix));

after(() => dom.window.close());
afterEach(() => {
  entries = [];
  workspace = [];
  shares = [];
  answers = {};
  calls = [];
  document.body.innerHTML = "";
});

const { createRoot } = await import("react-dom/client");
const { PaneHost } = await import("./PaneHost");
const { openPaneTab } = await import("../tabs/registry");
const { LibraryList, libraryErrorText } = await import("./LibraryList");
const { ShareNotice } = await import("./ShareNotice");
const { SetupStage, setupLines } = await import("./SetupStage");
const { ArtifactApiError } = await import("../lib/api");
const { ARTIFACT_OPEN_EVENT, CONVERSATIONS_CHANGED_EVENT, LIBRARY_CHANGED_EVENT } = await import(
  "../hooks/use-artifacts"
);
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

const CHANGES = "changes-pane";
const flush = () => act(async () => new Promise<void>((r) => setTimeout(r, 0)));

async function mount(node: React.ReactNode) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  // The app root gives every tooltip its provider.
  await act(async () => root.render(<TooltipProvider>{node}</TooltipProvider>));
  await flush();
  await flush();
  // Tabs open on request, as in Codex: open the Library tab, then open an Overview tab.
  if (openPaneTab({ kind: "library", ref: null, preview: false })) {
    await flush();
    await act(async () =>
      host.querySelector<HTMLButtonElement>(`[aria-label="${msg("artifacts.new_tab")}"]`)?.click(),
    );
    await flush();
  }
  return {
    host,
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const button = (label: string, scope: ParentNode = document) =>
  [...scope.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => b.textContent === label || b.getAttribute("aria-label") === label,
  );

async function click(label: string, scope: ParentNode = document) {
  const target = button(label, scope);
  assert.ok(target, `button ${label}`);
  await act(async () => target.click());
  await flush();
}

// The row's box is its first button: a click on it opens the artifact.
const rowButton = (row: Element) => row.querySelector<HTMLButtonElement>(":scope > div > button")!;

// The info icon's facts show in a tooltip, which a keyboard focus opens.
async function infoText(row: Element) {
  const trigger = button(msg("artifacts.info.label"), row);
  assert.ok(trigger, "the row has an info icon");
  await act(async () => trigger.focus());
  await flush();
  const text = document.querySelector('[role="tooltip"]')?.textContent ?? "";
  await act(async () => trigger.blur());
  await flush();
  return text;
}

async function clickRow(row: Element) {
  await act(async () => rowButton(row).click());
  await flush();
}

// Rename and Delete live in the row's right-click menu.
async function menuItem(row: Element, label: string) {
  await act(async () => {
    rowButton(row).dispatchEvent(
      new dom.window.MouseEvent("contextmenu", { bubbles: true, clientX: 5, clientY: 5 }),
    );
  });
  await flush();
  const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
    (i) => i.textContent === label,
  );
  assert.ok(item, `menu item ${label}`);
  await act(async () => item.click());
  await flush();
}

async function type(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    dom.window.HTMLInputElement.prototype,
    "value",
  )!.set!;
  await act(async () => {
    setter.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

const libraryTab = (host: HTMLElement) =>
  [...host.querySelectorAll<HTMLButtonElement>('[role="group"] button')].find((b) =>
    b.textContent?.startsWith(msg("artifacts.library.tab")),
  );

const status = () => document.querySelector('[role="status"]')?.textContent ?? null;

void it("names a rate limit with its wait, a missing item, and any other failure", () => {
  assert.equal(
    libraryErrorText(new ArtifactApiError(429, "rate_limit.exceeded", { retry_after: 30 })),
    formatMsg("artifacts.share.rate_limited", { seconds: 30 }),
  );
  assert.equal(
    libraryErrorText(new ArtifactApiError(404, "artifacts.not_found")),
    msg("artifacts.library.gone"),
  );
  assert.equal(libraryErrorText(new Error("x")), msg("artifacts.library.failed"));
});

void it("shows the Artifacts tab as a closable tab, also with an empty library", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  const tab = libraryTab(view.host);
  assert.ok(tab);
  const close = button(
    formatMsg("artifacts.close_tab", { title: msg("artifacts.library.tab") }),
    tab.parentElement!,
  );
  assert.ok(close, "an opened tab has a close button beside it, as in Codex");
  await act(async () => close.click());
  await flush();
  assert.equal(libraryTab(view.host), undefined);
  await view.unmount();
});

void it("lists each entry with its name, kind and last change, and a dot for a waiting share", async () => {
  entries = [
    entry("e1", { title: "Labeler" }),
    entry("e2", { kind: "react", role: "viewer", shared_by: "owner@example.test" }),
  ];
  shares = [received("s1")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  const tab = libraryTab(view.host);
  assert.ok(tab);
  assert.ok(tab.querySelector("[data-share-dot]"), "a dot shows while a share waits");
  await act(async () => tab.click());
  await flush();
  assert.equal(tab.querySelector("[data-share-dot]"), null);
  const rows = [...view.host.querySelectorAll<HTMLElement>("[data-entry]")];
  assert.deepEqual(
    rows.map((r) => r.getAttribute("data-entry")),
    ["e1", "e2"],
  );
  assert.ok(rows[0]!.textContent?.includes("Labeler"));
  const shared = await infoText(rows[1]!);
  assert.ok(shared.includes(msg("artifacts.info.shared_by")) && shared.includes("owner@example.test"));
  assert.ok(!rows[0]!.textContent?.includes("owner@example.test"), "the facts live in the info icon");
  // The owner gets Rename, Share and Delete; a member gets only Remove.
  assert.ok(button(formatMsg("artifacts.library.rename", { title: "Labeler" }), rows[0]!));
  assert.ok(button(msg("share.button"), rows[0]!));
  assert.ok(button(formatMsg("artifacts.library.delete", { title: "Labeler" }), rows[0]!));
  assert.equal(button(msg("share.button"), rows[1]!), undefined);
  assert.ok(button(formatMsg("artifacts.library.leave", { title: "entry e2" }), rows[1]!));
  // The notice for the waiting share sits above the list.
  assert.ok(view.host.querySelector('[data-share="s1"]'));
  await view.unmount();
});

void it("gives a name's direction to the name only, so each row starts at the page's start edge", async () => {
  entries = [entry("e1", { title: "Labeler" })];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => libraryTab(view.host)!.click());
  await flush();
  const row = view.host.querySelector<HTMLElement>('[data-entry="e1"]')!;
  const name = [...row.querySelectorAll("span")].find((s) => s.textContent === entries[0]!.title)!;
  assert.equal(name.dir, "auto");
  for (let el = name.parentElement; el && el !== row; el = el.parentElement) assert.equal(el.dir, "");
  await view.unmount();
});

void it("keeps the Artifacts tab selected when the library becomes empty", async () => {
  entries = [entry("e1")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => libraryTab(view.host)!.click());
  await flush();
  assert.equal(libraryTab(view.host)?.getAttribute("aria-current"), "true");
  entries = [];
  await act(async () => window.dispatchEvent(new CustomEvent(LIBRARY_CHANGED_EVENT)));
  await flush();
  await flush();
  assert.equal(libraryTab(view.host)?.getAttribute("aria-current"), "true");
  assert.equal(view.host.querySelector("[data-entry]"), null);
  await view.unmount();
});

void it("deletes an entry only after one confirm", async () => {
  answers["DELETE /artifact-library/e1"] = () => new Response(null, { status: 204 });
  let changed = 0;
  const onChange = () => changed++;
  window.addEventListener(LIBRARY_CHANGED_EVENT, onChange);
  const view = await mount(
    <LibraryList entries={[entry("e1", { title: "Labeler" })] as never} conversationId="c1" />,
  );
  await menuItem(
    view.host.querySelector("[data-entry]")!,
    formatMsg("artifacts.library.delete", { title: "Labeler" }),
  );
  assert.equal(called("DELETE", "/artifact-library/e1").length, 0, "the first click only asks");
  assert.ok(
    document.body.textContent?.includes(
      formatMsg("artifacts.library.delete_title", { title: "Labeler" }),
    ),
  );
  await click(msg("artifacts.library.delete_confirm"));
  assert.equal(called("DELETE", "/artifact-library/e1").length, 1);
  assert.equal(changed, 1);
  window.removeEventListener(LIBRARY_CHANGED_EVENT, onChange);
  await view.unmount();
});

void it("renames an entry", async () => {
  answers["PATCH /artifact-library/e1"] = () => Response.json(entry("e1", { title: "New" }));
  const view = await mount(
    <LibraryList entries={[entry("e1", { title: "Old" })] as never} conversationId="c1" />,
  );
  await menuItem(
    view.host.querySelector("[data-entry]")!,
    formatMsg("artifacts.library.rename", { title: "Old" }),
  );
  const input = document.querySelector<HTMLInputElement>(
    `input[aria-label="${msg("artifacts.library.name")}"]`,
  );
  assert.ok(input);
  await type(input, "New");
  await click(msg("artifacts.library.save_confirm"));
  assert.deepEqual(called("PATCH", "/artifact-library/e1")[0]?.body, { title: "New" });
  await view.unmount();
});

void it("shows a new title at once, puts the old one back on a failure, and keeps the typed title", async () => {
  entries = [entry("e9", { title: "Old" })];
  let reply: (response: Response) => void = () => {};
  answers["PATCH /artifact-library/e9"] = () => new Promise((resolve) => (reply = resolve));
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => libraryTab(view.host)!.click());
  await flush();
  const row = () => view.host.querySelector("[data-entry]")!;
  const field = () =>
    document.querySelector<HTMLInputElement>(`input[aria-label="${msg("artifacts.library.name")}"]`);
  const rename = (title: string) =>
    click(formatMsg("artifacts.library.rename", { title }), row());
  await rename("Old");
  await type(field()!, "New");
  await click(msg("artifacts.library.save_confirm"));
  assert.ok(rowButton(row()).textContent!.includes("New"), "before the answer");
  await act(async () => reply(Response.json({ detail: "down" }, { status: 500 })));
  await flush();
  assert.ok(rowButton(row()).textContent!.includes("Old"));
  await rename("Old");
  assert.equal(field()!.value, "New");
  // A list read from before the save answers with the old title: the new one stays.
  await click(msg("artifacts.library.save_confirm"));
  await act(async () => window.dispatchEvent(new CustomEvent(LIBRARY_CHANGED_EVENT)));
  await flush();
  assert.ok(rowButton(row()).textContent!.includes("New"));
  entries = [entry("e9", { title: "New" })];
  await act(async () => reply(Response.json(entry("e9", { title: "New" }))));
  await flush();
  assert.ok(rowButton(row()).textContent!.includes("New"));
  await view.unmount();
});

void it("starts a rename from the new title when an older rename failed", async () => {
  entries = [entry("e8", { title: "Old" })];
  const replies: Array<(response: Response) => void> = [];
  answers["PATCH /artifact-library/e8"] = () => new Promise((resolve) => replies.push(resolve));
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => libraryTab(view.host)!.click());
  await flush();
  const row = () => view.host.querySelector("[data-entry]")!;
  const field = () =>
    document.querySelector<HTMLInputElement>(`input[aria-label="${msg("artifacts.library.name")}"]`)!;
  const rename = (title: string) =>
    click(formatMsg("artifacts.library.rename", { title }), row());
  await rename("Old");
  await type(field(), "One");
  await click(msg("artifacts.library.save_confirm"));
  await rename("One");
  await type(field(), "Two");
  await click(msg("artifacts.library.save_confirm"));
  await act(async () => replies[0]!(Response.json({ detail: "down" }, { status: 500 })));
  await flush();
  entries = [entry("e8", { title: "Two" })];
  await act(async () => replies[1]!(Response.json(entry("e8", { title: "Two" }))));
  await flush();
  await rename("Two");
  assert.equal(field().value, "Two");
  await view.unmount();
});

void it("removes a shared entry from a member's library, and offers no rename", async () => {
  answers["DELETE /artifact-library/e1"] = () => new Response(null, { status: 204 });
  const view = await mount(
    <LibraryList
      entries={[entry("e1", { title: "Shared", role: "editor", shared_by: "owner@example.test" })] as never}
      conversationId="c1"
    />,
  );
  const row = view.host.querySelector("[data-entry]")!;
  assert.equal(button(formatMsg("artifacts.library.rename", { title: "Shared" }), row), undefined);
  await menuItem(row, formatMsg("artifacts.library.leave", { title: "Shared" }));
  assert.ok(document.body.textContent?.includes(msg("artifacts.library.leave_description")));
  await click(msg("artifacts.library.leave_confirm"));
  assert.equal(called("DELETE", "/artifact-library/e1").length, 1);
  await view.unmount();
});

void it("renames and deletes a workspace artifact from its row", async () => {
  answers["PATCH /artifacts/a1"] = () => Response.json(summary("a1", { title: "New" }));
  answers["DELETE /artifacts/a1"] = () => new Response(null, { status: 204 });
  const view = await mount(
    <LibraryList entries={[]} artifacts={[summary("a1", { title: "Report" })] as never} conversationId="c1" />,
  );
  const row = view.host.querySelector("[data-artifact]")!;
  await act(async () => button(formatMsg("artifacts.library.rename", { title: "Report" }), row)!.click());
  await flush();
  const input = document.querySelector<HTMLInputElement>(
    `input[aria-label="${msg("artifacts.library.name")}"]`,
  )!;
  await type(input, "New");
  await click(msg("artifacts.library.save_confirm"));
  assert.deepEqual(called("PATCH", "/artifacts/a1")[0]?.body, { title: "New" });
  await act(async () => button(formatMsg("artifacts.library.delete", { title: "Report" }), row)!.click());
  await flush();
  assert.equal(called("DELETE", "/artifacts/a1").length, 0, "the first click only asks");
  assert.ok(document.body.textContent?.includes(msg("artifacts.delete_description")));
  await click(msg("artifacts.library.delete_confirm"));
  assert.equal(called("DELETE", "/artifacts/a1").length, 1);
  await view.unmount();
});

void it("opens an entry in this chat, and names the columns that do not fit", async () => {
  const opened: unknown[] = [];
  const onOpen = (e: Event) => opened.push((e as CustomEvent).detail);
  window.addEventListener(ARTIFACT_OPEN_EVENT, onOpen);
  answers["POST /artifact-library/e1/open"] = () =>
    Response.json({
      result: "opened",
      missing_columns: [],
      artifact: { id: "a9", title: "Labeler", kind: "html" },
      setup: null,
    });
  answers["POST /artifact-library/e2/open"] = () =>
    Response.json({
      result: "columns_do_not_fit",
      missing_columns: ["label", "score"],
      artifact: null,
      setup: null,
    });
  const view = await mount(
    <LibraryList
      entries={[entry("e1", { title: "Labeler" }), entry("e2", { title: "Other" })] as never}
      conversationId="c1"
    />,
  );
  const [first, second] = [...view.host.querySelectorAll<HTMLElement>("[data-entry]")];
  await clickRow(first!);
  assert.deepEqual(called("POST", "/artifact-library/e1/open")[0]?.body, { conversation_id: "c1" });
  assert.deepEqual(opened, [{ id: "a9", title: "Labeler", kind: "html" }]);
  await clickRow(second!);
  assert.equal(
    second!.querySelector('[role="status"]')?.textContent,
    formatMsg("artifacts.library.columns_missing", { columns: "label, score" }),
  );
  window.removeEventListener(ARTIFACT_OPEN_EVENT, onOpen);
  await view.unmount();
});

void it("shows the Artifacts tab with the artifacts of other chats, and opens the same artifact", async () => {
  workspace = [
    summary("a1", { title: "Report" }),
    summary("a2", { conversation_id: null, conversation_title: null }),
  ];
  const opened: unknown[] = [];
  const onOpen = (e: Event) => opened.push((e as CustomEvent).detail);
  window.addEventListener(ARTIFACT_OPEN_EVENT, onOpen);
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  const tab = libraryTab(view.host);
  assert.ok(tab, "an artifact of another chat is enough for the tab");
  await act(async () => tab.click());
  await flush();
  const rows = [...view.host.querySelectorAll<HTMLElement>("[data-artifact]")];
  assert.deepEqual(
    rows.map((r) => r.dataset.artifact),
    ["a1", "a2"],
  );
  assert.ok((await infoText(rows[0]!)).includes("Other chat"));
  assert.ok((await infoText(rows[1]!)).includes(msg("artifacts.info.chat_deleted")));
  const artifactReads = called("GET", "/artifacts").length;
  const libraryReads = called("GET", "/artifact-library").length;
  const shareReads = called("GET", "/artifact-library/shares/received").length;
  await clickRow(rows[0]!);
  assert.deepEqual(opened, [{ id: "a1", title: "Report", kind: "markdown" }]);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0, "open makes no copy");
  assert.equal(
    called("GET", "/artifacts").length,
    artifactReads + 1,
    "an open reads the list again",
  );
  assert.equal(
    called("GET", "/artifact-library").length,
    libraryReads,
    "an open does not read the library",
  );
  assert.equal(
    called("GET", "/artifact-library/shares/received").length,
    shareReads,
    "an open does not read the shares",
  );
  window.removeEventListener(ARTIFACT_OPEN_EVENT, onOpen);
  await view.unmount();
});

void it("reads the workspace artifacts again after a chat delete or rename", async () => {
  const store = readFileSync(
    fileURLToPath(new URL("../../agent-panel/hooks/use-conversation-store.ts", import.meta.url)),
    "utf8",
  );
  assert.ok(
    store.includes(`CONVERSATIONS_CHANGED_EVENT = "${CONVERSATIONS_CHANGED_EVENT}"`),
    "the chat store sends the event that this list listens to",
  );
  workspace = [summary("a1", { title: "Report" })];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => libraryTab(view.host)!.click());
  await flush();
  assert.ok((await infoText(view.host.querySelector("[data-artifact]")!)).includes("Other chat"));
  workspace = [summary("a1", { title: "Report", conversation_id: null, conversation_title: null })];
  const libraryReads = called("GET", "/artifact-library").length;
  await act(async () => window.dispatchEvent(new CustomEvent(CONVERSATIONS_CHANGED_EVENT)));
  await flush();
  assert.ok(
    (await infoText(view.host.querySelector("[data-artifact]")!)).includes(
      msg("artifacts.info.chat_deleted"),
    ),
    "the deleted chat shows at once",
  );
  assert.equal(
    called("GET", "/artifact-library").length,
    libraryReads,
    "a chat change does not read the library",
  );
  await view.unmount();
});

void it("disables the box with no chat", async () => {
  const view = await mount(<LibraryList entries={[entry("e1")] as never} conversationId={null} />);
  assert.equal(rowButton(view.host.querySelector("[data-entry]")!).disabled, true);
  await view.unmount();
});

void it("shows a received share with the sender, the name and a warning, and accepts or declines it", async () => {
  answers["POST /artifact-library/shares/s1/accept"] = () =>
    Response.json({ result: "saved", entry: entry("e1"), limit: 200 });
  answers["POST /artifact-library/shares/s2/decline"] = () => new Response(null, { status: 204 });
  let changed = 0;
  const onChange = () => changed++;
  window.addEventListener(LIBRARY_CHANGED_EVENT, onChange);
  const view = await mount(
    <>
      <ShareNotice share={received("s1") as never} />
      <ShareNotice share={received("s2", { update: true, version_number: 3 }) as never} />
    </>,
  );
  const [first, second] = [...view.host.querySelectorAll<HTMLElement>("[data-share]")];
  assert.ok(
    first!.textContent?.includes(
      formatMsg("artifacts.share.notice", { email: "owner@example.test", title: "Labeler", n: 2 }),
    ),
  );
  assert.ok(first!.textContent?.includes(msg("artifacts.share.warning")));
  assert.ok(
    second!.textContent?.includes(
      formatMsg("artifacts.share.notice_update", {
        email: "owner@example.test",
        title: "Labeler",
        n: 3,
      }),
    ),
  );
  assert.ok(
    button(msg("artifacts.share.accept_update"), second!),
    "an update offers to take the update",
  );
  await click(msg("artifacts.share.accept"), first!);
  await click(msg("artifacts.share.decline"), second!);
  assert.equal(called("POST", "/artifact-library/shares/s1/accept").length, 1);
  assert.equal(called("POST", "/artifact-library/shares/s2/decline").length, 1);
  // Accept makes a library entry and no chat.
  assert.equal(calls.filter((c) => c.path.includes("conversation")).length, 0);
  assert.equal(changed, 2);
  window.removeEventListener(LIBRARY_CHANGED_EVENT, onChange);
  await view.unmount();
});

void it("drops a stale notice when its share is gone", async () => {
  answers["POST /artifact-library/shares/s1/accept"] = () =>
    Response.json({ code: "artifacts.not_found" }, { status: 404 });
  answers["POST /artifact-library/shares/s2/decline"] = () =>
    Response.json({ code: "artifacts.not_found" }, { status: 404 });
  answers["POST /artifact-library/shares/s3/decline"] = () =>
    Response.json({ code: "x" }, { status: 500 });
  let changed = 0;
  const onChange = () => changed++;
  window.addEventListener(LIBRARY_CHANGED_EVENT, onChange);
  const view = await mount(
    <>
      <ShareNotice share={received("s1") as never} />
      <ShareNotice share={received("s2") as never} />
      <ShareNotice share={received("s3") as never} />
    </>,
  );
  const [first, second, third] = [...view.host.querySelectorAll<HTMLElement>("[data-share]")];
  await click(msg("artifacts.share.accept"), first!);
  await click(msg("artifacts.share.decline"), second!);
  assert.equal(changed, 2, "each 404 reads the lists again");
  await click(msg("artifacts.share.decline"), third!);
  assert.equal(changed, 2, "another failure keeps the notice");
  assert.equal(
    third!.querySelector('[role="status"]')?.textContent,
    msg("artifacts.library.failed"),
  );
  window.removeEventListener(LIBRARY_CHANGED_EVENT, onChange);
  await view.unmount();
});

const report = {
  reads_data: true,
  writes_data: true,
  columns: ["label"],
  storage: false,
  model_calls: true,
  jobs: false,
  network: true,
  connectors: ["github"],
  dynamic: false,
};

void it("lists what the shared code does, or that it does nothing", () => {
  assert.deepEqual(setupLines(report), [
    msg("artifacts.setup.reads_data"),
    msg("artifacts.setup.writes_data"),
    formatMsg("artifacts.setup.columns", { columns: "label" }),
    msg("artifacts.setup.model_calls"),
    msg("artifacts.setup.network"),
    formatMsg("artifacts.setup.connectors", { connectors: "github" }),
  ]);
  const none = {
    ...report,
    reads_data: false,
    writes_data: false,
    columns: [],
    model_calls: false,
    network: false,
    connectors: [],
  };
  assert.deepEqual(setupLines(none), [msg("artifacts.setup.nothing")]);
  assert.deepEqual(setupLines({ ...none, dynamic: true }), [msg("artifacts.setup.dynamic")]);
});

void it("keeps the network off until the receiver turns it on, then confirms", async () => {
  answers["POST /artifacts/a1/setup/confirm"] = () =>
    Response.json({ artifact_id: "a1", state: "confirmed", network_enabled: true, report });
  let confirmed = 0;
  const setup = { artifact_id: "a1", state: "pending" as const, network_enabled: false, report };
  const view = await mount(<SetupStage setup={setup} onConfirmed={() => confirmed++} />);
  assert.ok(view.host.textContent?.includes(msg("artifacts.setup.own_account")));
  assert.ok(view.host.textContent?.includes(msg("artifacts.setup.scan_note")));
  const toggle = view.host.querySelector<HTMLButtonElement>('[role="switch"]');
  assert.equal(toggle?.getAttribute("aria-checked"), "false");
  await act(async () => toggle!.click());
  assert.equal(toggle?.getAttribute("aria-checked"), "true");
  await click(msg("artifacts.setup.confirm"), view.host);
  assert.deepEqual(called("POST", "/artifacts/a1/setup/confirm")[0]?.body, { network: true });
  assert.equal(confirmed, 1);
  await view.unmount();
});

void it("shows the setup stage in place of a shared UI until the receiver confirms", async () => {
  let state: "pending" | "confirmed" = "pending";
  answers["GET /artifacts/a1"] = () =>
    Response.json({
      id: "a1",
      title: "Labeler",
      kind: "html",
      content: "<p>ui</p>",
      latest_version: 1,
    });
  answers["GET /artifacts/a1/setup"] = () =>
    Response.json({ artifact_id: "a1", state, network_enabled: false, report });
  answers["POST /artifacts/a1/setup/confirm"] = () => {
    state = "confirmed";
    return Response.json({ artifact_id: "a1", state, network_enabled: false, report });
  };
  const { openArtifact } = await import("../hooks/use-artifacts");
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => void openArtifact({ id: "a1", title: "Labeler", kind: "html" }));
  await flush();
  await flush();
  const stage = () =>
    view.host.querySelector(`section[aria-label="${msg("artifacts.setup.title")}"]`);
  assert.ok(stage(), "the stage shows before the first render");
  assert.equal(
    view.host.querySelector("iframe"),
    null,
    "the UI does not render before the confirm",
  );
  // A UI that waits for its setup is not the receiver's yet, so the header has no Share.
  assert.equal(button(msg("share.button"), view.host), undefined);
  await click(msg("artifacts.setup.confirm"), view.host);
  await flush();
  assert.deepEqual(called("POST", "/artifacts/a1/setup/confirm")[0]?.body, { network: false });
  assert.equal(stage(), null, "the stage goes away after the confirm");
  assert.ok(button(msg("share.button"), view.host));
  await view.unmount();
});
