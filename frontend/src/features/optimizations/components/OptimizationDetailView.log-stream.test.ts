/*
 * Mounts the whole run page in jsdom against a fake API that keeps one log, one
 * status stream and one log stream, as the backend does.
 */
import assert from "node:assert/strict";
import { Module, registerHooks } from "node:module";
import path from "node:path";
import { after, afterEach, beforeEach, describe, it } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
const { window: win } = dom;
class IdleObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
const matchMedia = (media: string) => ({
  matches: false,
  media,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
Object.assign(win, { matchMedia });
Object.assign(globalThis, {
  React,
  window: win,
  self: win,
  document: win.document,
  customElements: win.customElements,
  HTMLElement: win.HTMLElement,
  HTMLInputElement: win.HTMLInputElement,
  SVGElement: win.SVGElement,
  Element: win.Element,
  Node: win.Node,
  NodeFilter: win.NodeFilter,
  DocumentFragment: win.DocumentFragment,
  Event: win.Event,
  CustomEvent: win.CustomEvent,
  MouseEvent: win.MouseEvent,
  KeyboardEvent: win.KeyboardEvent,
  MutationObserver: win.MutationObserver,
  localStorage: win.localStorage,
  sessionStorage: win.sessionStorage,
  requestAnimationFrame: win.requestAnimationFrame.bind(win),
  cancelAnimationFrame: win.cancelAnimationFrame.bind(win),
  getComputedStyle: win.getComputedStyle.bind(win),
  ResizeObserver: IdleObserver,
  IntersectionObserver: IdleObserver,
  matchMedia,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: win.navigator });
after(() => win.close());

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
function stub(id: string, exports: Record<string, unknown>) {
  const resolved = jiti.resolve(id);
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module;
}

let tab = "overview";
// getJob caches a first load for some seconds, so each test opens its own run.
let runId = "run0";
let runs = 0;
let toasts = 0;
let storageEvents = 0;
const tabListeners = new Set<() => void>();
const router = { push() {}, replace() {}, refresh() {}, prefetch() {} };
stub("next/navigation", {
  useParams: () => ({ id: runId }),
  usePathname: () => `/optimizations/${runId}`,
  useRouter: () => router,
  useSearchParams: () => {
    const current = React.useSyncExternalStore(
      (listener) => (tabListeners.add(listener), () => tabListeners.delete(listener)),
      () => tab,
    );
    return React.useMemo(() => new URLSearchParams({ tab: current }), [current]);
  },
});
stub("next-auth/react", {
  getSession: async () => null,
  useSession: () => ({ data: null, status: "authenticated" }),
});
stub("./OverviewTab", { OverviewTab: () => null });
stub("./RunCostChip", { RunCostChip: () => null });
win.addEventListener("storage-changed", () => (storageEvents += 1));

type Row = {
  id: number;
  timestamp: string;
  level: string;
  logger: string;
  message: string;
  event?: string;
};
type Sink = ReadableStreamDefaultController<Uint8Array>;
const encoder = new TextEncoder();
const send = (sink: Sink, event: string, data: unknown, id?: number) =>
  sink.enqueue(
    encoder.encode(
      `${id === undefined ? "" : `id: ${id}\n`}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`,
    ),
  );
let rows: Row[] = [];
let status = "running";
let progress = 0;
let logRequests: string[] = [];
let logSink: Sink | null = null;
let statusSink: Sink | null = null;

/** One held response. It ends the way fetch ends when the page aborts it. */
function held(signal: AbortSignal, onOpen: (sink: Sink) => void, onClose: () => void) {
  const body = new ReadableStream<Uint8Array>({
    start(sink) {
      onOpen(sink);
      signal.addEventListener("abort", () => {
        onClose();
        sink.error(Object.assign(new Error("aborted"), { name: "AbortError" }));
      });
    },
  });
  return new Response(body, { headers: { "content-type": "text/event-stream" } });
}
const json = (body: unknown, code = 200) => new Response(JSON.stringify(body), { status: code });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://example.test");
  if (url.pathname.endsWith("/logs/stream")) {
    logRequests.push(url.search);
    const from = Number(url.searchParams.get("after_id") ?? 0);
    return held(
      init!.signal!,
      (sink) => {
        logSink = sink;
        const backlog = rows.filter((row) => row.id > from);
        if (backlog.length) send(sink, "logs", { entries: backlog }, backlog.at(-1)!.id);
      },
      () => (logSink = null),
    );
  }
  if (url.pathname.endsWith(`/${runId}/stream`))
    return held(
      init!.signal!,
      (sink) => (statusSink = sink),
      () => (statusSink = null),
    );
  if (url.pathname.endsWith(`/optimizations/${runId}`)) {
    const since = Number(url.searchParams.get("since_log") ?? 0);
    return json({
      optimization_id: runId,
      optimization_type: "blackbox",
      status,
      name: "Run",
      created_at: "2026-12-20T00:00:00Z",
      latest_metrics: {},
      progress_events: [],
      progress_offset: 0,
      logs: rows.slice(since),
      logs_offset: since,
    });
  }
  return json({ detail: "not found" }, 404);
}) as typeof fetch;

const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await jiti.import<{
  TooltipProvider: React.ComponentType<{ children: React.ReactNode }>;
}>("@/shared/ui/primitives/tooltip");
const { toast } = await jiti.import<{ toast: Record<string, unknown> }>("react-toastify");
toast.warning = () => (toasts += 1);
const { OptimizationDetailView } = await jiti.import<{
  OptimizationDetailView: React.ComponentType;
}>("./OptimizationDetailView");

let root: ReturnType<typeof createRoot>;
let host: HTMLElement;
const settle = (ms = 30) => act(() => new Promise<void>((resolve) => setTimeout(resolve, ms)));
/** The API writes rows. An open log stream sends them, as the backend does. */
async function write(count: number, event?: string) {
  const fresh = Array.from({ length: count }, (): Row => {
    const id = rows.length + 1;
    const row = { id, timestamp: new Date(id * 1000).toISOString(), level: "INFO", logger: "t" };
    rows.push({ ...row, message: `[line-${id}]`, event });
    return rows.at(-1)!;
  });
  if (logSink) send(logSink, "logs", { entries: fresh }, rows.length);
  await settle();
}
/** One tick of the status stream. `progressed` makes the page fetch at once. */
async function tick(progressed = false) {
  if (progressed) progress += 1;
  assert.ok(statusSink, "the status stream is open");
  send(statusSink, "message", { status, log_count: rows.length, progress_count: progress });
  await settle();
}
async function openTab(next: string) {
  await act(async () => {
    tab = next;
    for (const listener of tabListeners) listener();
  });
  await settle();
}
/** Every row number on screen, oldest first; a double or a gap shows. */
const shown = () =>
  [...(host.textContent ?? "").matchAll(/\[line-(\d+)\]/g)]
    .map((m) => Number(m[1]))
    .sort((a, b) => a - b);
const upTo = (n: number) => Array.from({ length: n }, (_, i) => i + 1);
async function mount(first: string) {
  tab = first;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () =>
    root.render(
      React.createElement(TooltipProvider, null, React.createElement(OptimizationDetailView)),
    ),
  );
  await settle();
}

void describe("the run log stream is open on the Logs tab only", () => {
  beforeEach(async () => {
    runId = `run${(runs += 1)}`;
    rows = [];
    status = "running";
    progress = 0;
    logRequests = [];
    toasts = 0;
    storageEvents = 0;
    await write(3);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    host.remove();
  });

  void it("Overview sends no log request; Logs opens the stream and leaving closes it", async () => {
    await mount("overview");
    assert.deepEqual(logRequests, []);
    await openTab("logs");
    assert.deepEqual(logRequests, ["?after_id=3"]);
    assert.ok(logSink, "open on Logs");
    await openTab("overview");
    assert.equal(logSink, null, "closed on leave");
    assert.equal(logRequests.length, 1);
  });

  void it("rows stay complete and single across leave, return and a dropped connection", async () => {
    await mount("logs");
    await write(2);
    assert.deepEqual(shown(), upTo(5), "live rows");

    await openTab("overview");
    await write(2);
    await openTab("logs");
    // The stream resumes after row 5, the last row it got.
    assert.equal(logRequests.at(-1), "?after_id=5");
    assert.deepEqual(shown(), upTo(7), "return before a fetch");

    await openTab("overview");
    await write(2);
    await tick(true);
    await write(1);
    await openTab("logs");
    // A fetch delivered rows 8 and 9, so the stream sends them again.
    assert.equal(logRequests.at(-1), "?after_id=7");
    assert.deepEqual(shown(), upTo(10), "return after a fetch");

    logSink!.close();
    logSink = null;
    await write(2);
    await settle(1200);
    assert.equal(logRequests.at(-1), "?after_id=10");
    assert.deepEqual(shown(), upTo(12), "after a dropped connection");
  });

  void it("a run that ends on another tab shows its last rows", async () => {
    await mount("logs");
    await openTab("overview");
    await write(4);
    status = "success";
    await tick();
    await openTab("logs");
    assert.deepEqual(shown(), upTo(7));
    assert.equal(logRequests.length, 1, "a finished run opens no stream");
  });

  void it("a new storage-full row shows its toast once, on any tab", async () => {
    await mount("overview");
    await write(1, "log.quota_full");
    await tick();
    assert.equal(toasts, 0);
    await settle(3100);
    assert.deepEqual([toasts, storageEvents], [1, 1], "the log fetch after the tick brings it");
    await openTab("logs");
    await openTab("overview");
    await write(1, "log.quota_full");
    await tick(true);
    assert.deepEqual([toasts, storageEvents], [1, 1], "one time only");
  });

  void it("a storage-full row that arrives on the Logs tab shows its toast at once", async () => {
    await mount("logs");
    await write(1, "log.quota_full");
    assert.equal(toasts, 1);
    await openTab("overview");
    await tick(true);
    assert.equal(toasts, 1, "not again when the fetch brings the same row");
  });

  void it("a storage-full row from before the first load stays silent", async () => {
    await write(1, "log.quota_full");
    await mount("overview");
    await openTab("logs");
    await write(1);
    await openTab("overview");
    await tick(true);
    assert.equal(toasts, 0);
    await write(1, "log.quota_full");
    await tick(true);
    assert.equal(toasts, 1, "a later one still shows");
  });
});
