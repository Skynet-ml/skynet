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
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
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
let sent: Row[] = [];
let answers: Record<string, () => Response> = {};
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
  if (parsed.pathname.endsWith("/artifact-library/shares/sent")) return Response.json(sent);
  return new Promise<Response>(() => {});
}
const called = (method: string, suffix: string) =>
  calls.filter((c) => c.method === method && c.path.endsWith(suffix));

after(() => dom.window.close());
afterEach(() => {
  entries = [];
  workspace = [];
  shares = [];
  sent = [];
  answers = {};
  calls = [];
  document.body.innerHTML = "";
});

const { createRoot } = await import("react-dom/client");
const { PaneHost } = await import("./PaneHost");
const { LibraryList, SaveToLibraryButton, libraryErrorText } = await import("./LibraryList");
const { ShareUiButton } = await import("./ShareUiDialog");
const { ShareNotice } = await import("./ShareNotice");
const { SetupStage, setupLines } = await import("./SetupStage");
const { ArtifactApiError } = await import("../lib/api");
const { isShareable } = await import("../lib/types");
const { ARTIFACT_OPEN_EVENT, CONVERSATIONS_CHANGED_EVENT, LIBRARY_CHANGED_EVENT } = await import(
  "../hooks/use-artifacts"
);
const { formatMsg, msg } = await import("@/shared/lib/messages");

const CHANGES = "changes-pane";
const flush = () => act(async () => new Promise<void>((r) => setTimeout(r, 0)));

async function mount(node: React.ReactNode) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(node));
  await flush();
  await flush();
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

void it("shares only UI kinds", () => {
  assert.deepEqual(
    (["component_view", "html", "react", "app", "markdown", "code"] as const).map((k) =>
      isShareable(k),
    ),
    [true, true, true, true, false, false],
  );
});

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

void it("always shows the Artifacts tab as a fixed tab, also with an empty library", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  const tab = libraryTab(view.host);
  assert.ok(tab);
  assert.equal(
    tab.parentElement?.getAttribute("role"),
    "group",
    "a fixed tab has no close button beside it",
  );
  await view.unmount();
});

void it("lists each entry with its name, kind and last change, and a dot for a waiting share", async () => {
  entries = [
    entry("e1", { title: "Labeler" }),
    entry("e2", { kind: "react", shared_by: "owner@example.test" }),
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
  assert.ok(
    rows[1]!.textContent?.includes(
      formatMsg("artifacts.library.shared_by", { email: "owner@example.test" }),
    ),
  );
  assert.ok(button(msg("artifacts.library.open"), rows[0]!));
  assert.ok(button(formatMsg("artifacts.library.rename", { title: "Labeler" }), rows[0]!));
  assert.ok(button(formatMsg("artifacts.library.delete", { title: "Labeler" }), rows[0]!));
  // The notice for the waiting share sits above the list.
  assert.ok(view.host.querySelector('[data-share="s1"]'));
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
  await click(formatMsg("artifacts.library.delete", { title: "Labeler" }));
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
  await click(formatMsg("artifacts.library.rename", { title: "Old" }));
  const input = view.host.querySelector<HTMLInputElement>("form input");
  assert.ok(input);
  await type(input, "New");
  await click(msg("artifacts.library.rename_confirm"));
  assert.deepEqual(called("PATCH", "/artifact-library/e1")[0]?.body, { title: "New" });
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
  await click(msg("artifacts.library.open"), first!);
  assert.deepEqual(called("POST", "/artifact-library/e1/open")[0]?.body, { conversation_id: "c1" });
  assert.deepEqual(opened, [{ id: "a9", title: "Labeler", kind: "html" }]);
  await click(msg("artifacts.library.open"), second!);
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
  assert.ok(
    rows[0]!.textContent?.includes(
      formatMsg("artifacts.library.from_chat", { title: "Other chat" }),
    ),
  );
  assert.ok(rows[1]!.textContent?.includes(msg("artifacts.library.chat_deleted")));
  assert.ok(
    view.host.textContent?.includes(msg("artifacts.library.empty")),
    "the saved UIs keep their own list",
  );
  const artifactReads = called("GET", "/artifacts").length;
  const libraryReads = called("GET", "/artifact-library").length;
  const shareReads = called("GET", "/artifact-library/shares/received").length;
  await click(msg("artifacts.library.open"), rows[0]!);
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
  assert.ok(
    view.host.textContent?.includes(
      formatMsg("artifacts.library.from_chat", { title: "Other chat" }),
    ),
  );
  workspace = [summary("a1", { title: "Report", conversation_id: null, conversation_title: null })];
  const libraryReads = called("GET", "/artifact-library").length;
  await act(async () => window.dispatchEvent(new CustomEvent(CONVERSATIONS_CHANGED_EVENT)));
  await flush();
  assert.ok(
    view.host.textContent?.includes(msg("artifacts.library.chat_deleted")),
    "the deleted chat shows at once",
  );
  assert.equal(
    called("GET", "/artifact-library").length,
    libraryReads,
    "a chat change does not read the library",
  );
  await view.unmount();
});

void it("disables Open with no chat", async () => {
  const view = await mount(<LibraryList entries={[entry("e1")] as never} conversationId={null} />);
  assert.equal(button(msg("artifacts.library.open"), view.host)?.disabled, true);
  await view.unmount();
});

void it("saves a version under a name, and says when the library is full", async () => {
  let full = false;
  answers["POST /artifact-library"] = () =>
    Response.json(
      full
        ? { result: "library_full", entry: null, limit: 200 }
        : { result: "saved", entry: entry("e1", { latest_version: 2 }), limit: 200 },
    );
  const view = await mount(<SaveToLibraryButton artifactId="a1" title="Labeler" />);
  await click(msg("artifacts.library.save"));
  const input = document.querySelector<HTMLInputElement>('[role="dialog"] input');
  assert.equal(input?.value, "Labeler");
  await type(input!, "My labeler");
  await click(msg("artifacts.library.save_confirm"));
  assert.deepEqual(called("POST", "/artifact-library")[0]?.body, {
    artifact_id: "a1",
    title: "My labeler",
  });
  assert.equal(status(), formatMsg("artifacts.library.saved", { n: 2 }));
  full = true;
  await click(msg("artifacts.library.save_confirm"));
  assert.equal(status(), formatMsg("artifacts.library.full", { limit: 200 }));
  await view.unmount();
});

void it("sends no name when the user keeps the shown name, so the entry keeps its name", async () => {
  answers["POST /artifact-library"] = () =>
    Response.json({ result: "saved", entry: entry("e1", { latest_version: 3 }), limit: 200 });
  const view = await mount(<SaveToLibraryButton artifactId="a1" title="Labeler" />);
  await click(msg("artifacts.library.save"));
  await click(msg("artifacts.library.save_confirm"));
  assert.deepEqual(called("POST", "/artifact-library")[0]?.body, { artifact_id: "a1" });
  await view.unmount();
});

void it("shows no share control for a kind that cannot be shared", async () => {
  const view = await mount(<ShareUiButton artifactId="a1" kind="markdown" />);
  assert.equal(button(msg("artifacts.share.open"), view.host), undefined);
  await view.unmount();
});

void it("shares by email, lists the sent shares, and stops a pending one", async () => {
  answers["POST /artifact-library/shares"] = () => Response.json({ result: "sent" });
  answers["POST /artifact-library/shares/s1/stop"] = () =>
    Response.json({ ...sent[0], status: "stopped" });
  sent = [
    {
      id: "s1",
      recipient_email: "a@example.test",
      version_number: 1,
      status: "pending",
      created_at: "",
      responded_at: null,
    },
    {
      id: "s2",
      recipient_email: "b@example.test",
      version_number: 1,
      status: "accepted",
      created_at: "",
      responded_at: "",
    },
  ];
  const view = await mount(<ShareUiButton artifactId="a1" kind="react" />);
  await click(msg("artifacts.share.open"));
  assert.ok(called("GET", "/artifact-library/shares/sent?artifact_id=a1").length >= 1);
  assert.equal(button(msg("artifacts.share.send"))?.disabled, true, "send waits for an email");
  await type(
    document.querySelector<HTMLInputElement>('[role="dialog"] input[type="email"]')!,
    " c@example.test ",
  );
  await click(msg("artifacts.share.send"));
  assert.deepEqual(called("POST", "/artifact-library/shares")[0]?.body, {
    artifact_id: "a1",
    email: "c@example.test",
  });
  assert.equal(status(), msg("artifacts.share.sent"));
  const rows = [...document.querySelectorAll<HTMLElement>('[role="dialog"] [data-share]')];
  assert.equal(rows.length, 2);
  assert.ok(rows[1]!.textContent?.includes(msg("artifacts.share.status.accepted")));
  assert.equal(
    button(msg("artifacts.share.stop"), rows[1]!),
    undefined,
    "only a pending share stops",
  );
  await click(msg("artifacts.share.stop"), rows[0]!);
  assert.equal(called("POST", "/artifact-library/shares/s1/stop").length, 1);
  await view.unmount();
});

void it("shows the rate limit when the owner shares too often", async () => {
  answers["POST /artifact-library/shares"] = () =>
    Response.json({ code: "rate_limit.exceeded", params: { retry_after: 120 } }, { status: 429 });
  const view = await mount(<ShareUiButton artifactId="a1" kind="html" />);
  await click(msg("artifacts.share.open"));
  await type(
    document.querySelector<HTMLInputElement>('[role="dialog"] input[type="email"]')!,
    "c@example.test",
  );
  await click(msg("artifacts.share.send"));
  assert.equal(status(), formatMsg("artifacts.share.rate_limited", { seconds: 120 }));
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
  answers["GET /artifacts/a1/versions"] = () => Response.json([]);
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
  // A UI that waits for its setup is not the receiver's yet, so the header has no Save and no Share.
  assert.equal(button(msg("artifacts.library.save"), view.host), undefined);
  assert.equal(button(msg("artifacts.share.open"), view.host), undefined);
  await click(msg("artifacts.setup.confirm"), view.host);
  await flush();
  assert.deepEqual(called("POST", "/artifacts/a1/setup/confirm")[0]?.body, { network: false });
  assert.equal(stage(), null, "the stage goes away after the confirm");
  assert.ok(button(msg("artifacts.library.save"), view.host));
  assert.ok(button(msg("artifacts.share.open"), view.host));
  await view.unmount();
});
