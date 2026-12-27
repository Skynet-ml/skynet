import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Module, registerHooks } from "node:module";
import path from "node:path";
import { after, describe, it } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

// The view pulls in a skeleton stylesheet that Node cannot load.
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
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  self: dom.window,
  HTMLElement: dom.window.HTMLElement,
  customElements: dom.window.customElements,
  SVGElement: dom.window.SVGElement,
  KeyboardEvent: dom.window.KeyboardEvent,
  MutationObserver: dom.window.MutationObserver,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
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
Object.assign(dom.window, { matchMedia });
Object.assign(globalThis, { matchMedia });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
after(() => dom.window.close());
const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: {
    // The bundled packages of scripts/test-preload.cjs.
    ...JSON.parse(process.env.SKYNET_TEST_ALIASES ?? "{}"),
    "@/": `${path.join(process.cwd(), "src")}/`,
  },
});

function stub(id: string, exports: Record<string, unknown>) {
  const resolved = jiti.resolve(id);
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module;
}

stub("next/navigation", {
  useParams: () => ({}),
  useRouter: () => ({ push: () => {} }),
  useSearchParams: () => new URLSearchParams(),
});
stub("next-auth/react", { useSession: () => ({ data: null, status: "authenticated" }) });
const calls: string[] = [];
stub("@/shared/lib/api", {
  ...(await jiti.import<Record<string, unknown>>("@/shared/lib/api")),
  cancelJob: (id: string, source: string) => {
    calls.push(`cancel ${id} ${source}`);
    return Promise.resolve();
  },
  pauseJob: (id: string, source: string) => {
    calls.push(`pause ${id} ${source}`);
    return Promise.resolve();
  },
});

type Job = {
  status: string;
  stop_reason?: string | null;
  effective_role?: string | null;
  pausable?: boolean;
  resumable?: boolean;
};
type Actions = {
  canCancel: boolean;
  canPause: boolean;
  canManageShare: boolean;
  headerActionCounts: { wide: number | null; phone: number | null };
};
const {
  CancelRunButton,
  detailTabHref,
  levelShowsDetailTab,
  runHeaderActions,
  showsMetricCodeTab,
} = await jiti.import<{
  showsMetricCodeTab: (
    hasMetricCode: boolean,
    payloadPending: boolean,
    lastTabs: readonly string[] | undefined,
  ) => boolean;
  detailTabHref: (pathname: string, search: string, tab: string) => string;
  levelShowsDetailTab: (
    tab: string,
    isShare: boolean,
    levelAllows: boolean,
    linkedTab: string,
    currentTab: string,
  ) => boolean;
  CancelRunButton: React.ComponentType<{ id: string; source: "local"; onCancelled: () => void }>;
  runHeaderActions: (args: {
    job: Job;
    source: "local" | "hosted";
    isShare: boolean;
    shareCanInteract: boolean;
  }) => Actions;
}>("./OptimizationDetailView");

void describe("run page header actions (SKY-827)", () => {
  // wide counts on the owner's local run: share + clone + restart + pause + cancel + delete.
  const cases: [
    string,
    Job,
    boolean,
    Partial<Actions> & { wide: number | null; phone: number | null },
  ][] = [
    [
      "running",
      { status: "running", pausable: true },
      false,
      { canCancel: true, canPause: true, wide: 4, phone: 2 },
    ],
    [
      "pending",
      { status: "pending", pausable: false },
      false,
      { canCancel: true, canPause: false, wide: 3, phone: 2 },
    ],
    [
      "manual pause",
      { status: "paused", stop_reason: "user_paused", pausable: true, resumable: true },
      false,
      { canCancel: true, canPause: false, wide: 5, phone: 2 },
    ],
    [
      "budget pause",
      { status: "paused", stop_reason: "budget_projected", pausable: true, resumable: true },
      false,
      { canCancel: true, canPause: false, wide: 4, phone: 2 },
    ],
    [
      "viewer on a paused run",
      { status: "paused", effective_role: "viewer", pausable: true, resumable: true },
      false,
      { canCancel: false, canPause: false, wide: 1, phone: 0 },
    ],
    [
      "cancelled",
      { status: "cancelled", pausable: true, resumable: false },
      false,
      { canCancel: false, canPause: false, wide: 4, phone: 1 },
    ],
    [
      "share view of a paused run",
      { status: "paused", pausable: true, resumable: true },
      true,
      { canCancel: false, canPause: false, wide: 1, phone: null },
    ],
    [
      "share view of a running run",
      { status: "running", pausable: true },
      true,
      { canCancel: false, canPause: false, wide: 1, phone: null },
    ],
  ];
  for (const [name, job, isShare, want] of cases) {
    void it(name, () => {
      const got = runHeaderActions({ job, source: "local", isShare, shareCanInteract: isShare });
      if (want.canCancel !== undefined) assert.equal(got.canCancel, want.canCancel, "canCancel");
      if (want.canPause !== undefined) assert.equal(got.canPause, want.canPause, "canPause");
      assert.deepEqual(got.headerActionCounts, { wide: want.wide, phone: want.phone });
    });
  }
});

void describe("sharing a hosted run in the Mac app (SKY-1381)", () => {
  const canShare = (source: "local" | "hosted", effective_role: string | null, isShare = false) =>
    runHeaderActions({
      job: { status: "succeeded", effective_role },
      source,
      isShare,
      shareCanInteract: isShare,
    }).canManageShare;

  void it("the owner can share a run from either source", () => {
    assert.equal(canShare("hosted", null), true);
    assert.equal(canShare("local", null), true);
  });

  void it("a member or a share view cannot", () => {
    assert.equal(canShare("hosted", "editor"), false);
    assert.equal(canShare("hosted", "viewer"), false);
    assert.equal(canShare("hosted", null, true), false);
  });

  void it("the header gives the dialog the source of the run", () => {
    // The full view needs the job fetch, session and router, so check the call site.
    const view = readFileSync(new URL("./OptimizationDetailView.tsx", import.meta.url), "utf8");
    assert.match(
      view.replace(/\s+/g, " "),
      /\{canManageShare && \( <ShareDialog optimizationId=\{job\.optimization_id\} source=\{source\} \/> \)\}/,
    );
  });
});

void it("the Cancel button cancels the run and tells the sidebar (SKY-827)", async () => {
  const { act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  window.addEventListener("optimizations-changed", () => calls.push("optimizations-changed"));
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(
      React.createElement(CancelRunButton, {
        id: "run-1",
        source: "local",
        onCancelled: () => calls.push("refetch"),
      }),
    );
  });
  const button = host.querySelector("button");
  assert.ok(button);
  await act(async () => {
    button.click();
  });
  assert.deepEqual(calls, ["cancel run-1 local", "optimizations-changed", "refetch"]);
  await act(async () => root.unmount());
});

void it("the header shows CancelRunButton exactly when canCancel is true (SKY-827)", () => {
  // The full view needs the job fetch, session and router, so check the call site.
  const source = readFileSync(
    new URL("./OptimizationDetailView.tsx", import.meta.url),
    "utf8",
  ).replace(/\s+/g, " ");
  const guards = [...source.matchAll(/\{([^{}]+?) && \( <CancelRunButton /g)].map((m) => m[1]);
  assert.deepEqual(guards, ["canCancel"]);
  assert.equal(source.split("<CancelRunButton ").length - 1, 1);
  // A paused run is terminal, so polling stops: only this refetch shows the cancelled state.
  assert.match(
    source,
    /<CancelRunButton id=\{id\} source=\{source\} onCancelled=\{\(\) => void fetchJob\(\)\} \/>/,
  );
});

void it("the header shows Pause exactly when canPause is true off phones (SKY-827)", () => {
  // The full view needs the job fetch, session and router, so check the call site.
  const source = readFileSync(
    new URL("./OptimizationDetailView.tsx", import.meta.url),
    "utf8",
  ).replace(/\s+/g, " ");
  const guards = [
    ...source.matchAll(
      /\{([^{}]+?) && \( <TooltipButton tooltip=\{msg\("optimization\.pause_tooltip"\)\}> <Button [^>]*?onClick=\{handlePause\}/g,
    ),
  ].map((m) => m[1]);
  assert.deepEqual(guards, ["!isPhone && canPause"]);
});

void describe("the detail tab lives in the URL (SKY-1031)", () => {
  void it("Overview drops the tab key and keeps the other keys", () => {
    assert.equal(
      detailTabHref("/optimizations/r1", "tab=logs&step=3", "overview"),
      "/optimizations/r1?step=3",
    );
    assert.equal(detailTabHref("/optimizations/r1", "tab=logs", "overview"), "/optimizations/r1");
  });

  void it("another tab sets the tab key and keeps the other keys", () => {
    assert.equal(
      detailTabHref("/optimizations/r1", "step=3", "logs"),
      "/optimizations/r1?step=3&tab=logs",
    );
    assert.equal(
      detailTabHref("/optimizations/r1", "tab=logs&step=3", "config"),
      "/optimizations/r1?tab=config&step=3",
    );
  });

  void it("a gated tab shows only when it is linked, in the URL now, or in a share view", () => {
    assert.equal(
      levelShowsDetailTab("config", false, false, "config", "logs"),
      true,
      "first linked tab",
    );
    assert.equal(
      levelShowsDetailTab("config", false, false, "overview", "overview"),
      false,
      "gated",
    );
    assert.equal(
      levelShowsDetailTab("config", true, false, "overview", "overview"),
      true,
      "share view",
    );
    assert.equal(
      levelShowsDetailTab("logs", false, true, "config", "config"),
      true,
      "level allows",
    );
    // Back after a remount: the page opened on Overview, then Back set ?tab=code.
    assert.equal(
      levelShowsDetailTab("code", false, false, "overview", "code"),
      true,
      "the URL tab after Back",
    );
  });

  void it("the Code tab holds its place until the payload loads or fails", () => {
    assert.equal(showsMetricCodeTab(false, true, undefined), true, "first visit, payload pending");
    assert.equal(showsMetricCodeTab(false, true, ["overview", "code"]), true, "it was there last");
    assert.equal(showsMetricCodeTab(false, true, ["overview"]), false, "the run had no code");
    assert.equal(showsMetricCodeTab(false, false, ["overview", "code"]), false, "failed or empty");
    assert.equal(showsMetricCodeTab(true, false, ["overview"]), true, "loaded with code");
  });

  void it("remembers a run without code only from a loaded payload, not from the visible tabs", () => {
    const source = readFileSync(new URL("./OptimizationDetailView.tsx", import.meta.url), "utf8");
    assert.match(
      source,
      /const rememberCodeTab =\s+!jobIsBlackbox \|\| showsMetricCodeTab\(!!metricCode, !payload, shapeHint\?\.tabIds\);/,
    );
    assert.match(source, /tabIds: tabIdsWith\(rememberCodeTab\),/);
  });

  void it("captures the first linked tab once, so a later click keeps it", () => {
    const source = readFileSync(new URL("./OptimizationDetailView.tsx", import.meta.url), "utf8");
    assert.match(source, /const \[linkedDetailTab\] = useState\(detailTab\);/);
    assert.ok(!source.includes("const linkedDetailTab ="), "no per-render linked tab");
    assert.match(
      source.replace(/\s+/g, " "),
      /levelShowsDetailTab\(tab, isShare, levelTabGate\(tab\), linkedDetailTab, detailTab\)/,
      "the view passes the URL tab",
    );
  });
});
