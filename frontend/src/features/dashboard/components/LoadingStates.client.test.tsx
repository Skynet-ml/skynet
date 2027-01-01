/*
 * The loading states of the dashboard: the storage progress, the bones of
 * hidden columns, and the pager while a page loads.
 * LoadingStates.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  customElements: dom.window.customElements,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  // An open channel would keep the test process alive.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (() => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
})) as never;
globalThis.matchMedia = dom.window.matchMedia;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { SessionProvider } = await import("@/shared/providers/session-provider");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { SettingsModalProvider } = await import("@/features/settings");
const { BalanceProvider } = await import("@/features/billing");
const { ExperienceProvider } = await import("@/features/experience");
const { msg } = await import("@/shared/lib/messages");
const { layoutHint, rememberLayout } = await import("@/shared/lib/layout-hint");
const { JobsTabSkeleton } = await import("./DashboardSkeleton");
const { JobsTab } = await import("./JobsTab");
const { AdminDashboard } = await import("./AdminDashboard");
const { DashboardHeader } = await import("./DashboardHeader");
const { STAT_CELLS_KEY } = await import("../constants");
const { WorkspaceStrip } = await import("./WorkspaceStrip");
const { JOBS_LAYOUT_KEY } = await import("../lib/jobs-columns");

const session = {
  user: { email: "user@example.test", name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: "token",
};
let level = "expert";
globalThis.fetch = async (input) => {
  if (String(input).includes("/api/auth/session")) return Response.json(session);
  if (String(input).includes("include_usage=false")) return Response.json({ datasets: [] });
  // The storage scan stays open.
  if (String(input).includes("/datasets/library")) return new Promise<Response>(() => {});
  if (String(input).includes("/admin/dashboard")) {
    const days = Number(new URL(String(input), "https://example.test").searchParams.get("days"));
    return Response.json({
      days,
      totals: {},
      daily: [],
      // As many reasons as days, so each range has its own count.
      failure_reasons: Array.from({ length: days }, (_, i) => ({
        stage: `stage-${i}`,
        error_class: null,
        count: 1,
      })),
      top_events: [],
    });
  }
  if (String(input).includes("/account/experience")) return Response.json({ level });
  return Response.json({ detail: "none" }, { status: 404 });
};
Object.assign(globalThis, { DOMRect: dom.window.DOMRect });
after(() => dom.window.close());

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider session={session as never}>
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <AppRouterContext.Provider value={{ push() {}, replace() {} } as never}>
              <SearchParamsContext.Provider value={new URLSearchParams() as never}>
                <ExperienceProvider>
                  <BalanceProvider>
                    <SettingsModalProvider>{node}</SettingsModalProvider>
                  </BalanceProvider>
                </ExperienceProvider>
              </SearchParamsContext.Provider>
            </AppRouterContext.Provider>
          </TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  return { container, unmount: () => React.act(async () => root.unmount()) };
}

const settle = () =>
  React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))));

void test("a slow storage scan shows a named progress bar outside a live region", async (t) => {
  let now = 0;
  t.mock.method(performance, "now", () => now);
  t.mock.timers.enable({ apis: ["setInterval"] });
  const { container, unmount } = await mount(<WorkspaceStrip />);
  try {
    await settle();
    await React.act(async () => {
      now += 5500;
      t.mock.timers.tick(5500);
    });
    const bars = [...container.querySelectorAll('[role="progressbar"]')];
    assert.equal(bars.length, 1);
    assert.ok(bars[0]!.getAttribute("aria-label"));
    assert.equal(bars[0]!.closest('[role="status"], [aria-live]'), null);
  } finally {
    await unmount();
  }
});

void test("the bones of a run row leave out the columns that the level hides", async () => {
  rememberLayout(JOBS_LAYOUT_KEY, { groups: [1], shared: false, pager: false });
  const runIds: number[] = [];
  for (level of ["guided", "expert"]) {
    const { container, unmount } = await mount(<JobsTabSkeleton />);
    await settle();
    const row = [...container.querySelectorAll("tbody tr")].at(-1)!;
    assert.equal(
      row.querySelectorAll("td").length,
      container.querySelectorAll("thead th").length,
      level,
    );
    runIds.push(row.querySelectorAll("td .font-mono").length);
    await unmount();
  }
  assert.equal(runIds[0], 0, "the guided level shows no run id");
  assert.ok(runIds[1]! > 0);
});

const offsets: unknown[] = [];
const tab = (pageLoading: boolean, pageOffset = 20) => (
  <JobsTab
    data={{ items: [], total: 100_000 } as never}
    loading={false}
    pageLoading={pageLoading}
    waitProgress={null}
    error={null}
    filteredItems={[]}
    activeCount={0}
    clearAllFilters={() => {}}
    colResize={{ widths: {}, setColumnWidth() {}, resetAll() {}, hasResized: false }}
    sortKey="created_at"
    sortDir="desc"
    toggleSort={() => {}}
    filters={{}}
    setColumnFilter={() => {}}
    openFilter={null}
    setOpenFilter={() => {}}
    filterOptions={{}}
    showSharedColumns={false}
    sessionUser="user"
    selectedIds={new Set()}
    toggleRowSelected={() => {}}
    selectablePageIds={[]}
    pageAllSelected={false}
    pageSomeSelected={false}
    togglePageSelection={() => {}}
    pageOffset={pageOffset}
    setPageOffset={(value) => void offsets.push(value)}
    onOpenJob={() => {}}
  />
);

void test("the pager keeps the focus while its page loads, and starts no second load", async () => {
  offsets.length = 0;
  const { container, unmount } = await mount(tab(true));
  try {
    const next = container.querySelector<HTMLButtonElement>(
      `button[aria-label="${msg("auto.features.dashboard.components.jobstab.12")}"]`,
    );
    assert.ok(next);
    assert.equal(next.disabled, false);
    assert.equal(next.getAttribute("aria-disabled"), "true");
    next.focus();
    assert.equal(document.activeElement, next);
    await React.act(async () => next.click());
    assert.deepEqual(offsets, []);
  } finally {
    await unmount();
  }

  // The click that opens the first page turns its own button off: the focus stays there too.
  const first = await mount(tab(false, 0));
  try {
    const button = (key: Parameters<typeof msg>[0]) =>
      first.container.querySelector<HTMLButtonElement>(`button[aria-label="${msg(key)}"]`)!;
    const prev = button("auto.features.dashboard.components.jobstab.11");
    const next = button("auto.features.dashboard.components.jobstab.12");
    assert.equal(prev.disabled, false);
    assert.equal(prev.getAttribute("aria-disabled"), "true");
    assert.equal(next.getAttribute("aria-disabled"), null);
    await React.act(async () => prev.click());
    assert.deepEqual(offsets, []);
    await React.act(async () => next.click());
    assert.equal(offsets.length, 1);
  } finally {
    await first.unmount();
  }
});

void test("only page 1 sets the bones of the next visit", async () => {
  const last = { groups: [7], shared: false, pager: true };
  rememberLayout(JOBS_LAYOUT_KEY, last);
  const later = await mount(tab(false, 20));
  await later.unmount();
  assert.deepEqual(layoutHint(JOBS_LAYOUT_KEY), last);
  const first = await mount(tab(false, 0));
  await first.unmount();
  assert.deepEqual(layoutHint(JOBS_LAYOUT_KEY), { groups: [], shared: false, pager: true });
});

void test("only the tab that the dashboard opens on sets the cells of the next strip", async () => {
  const stats = {
    total: 3,
    success: 1,
    running: 0,
    failed: 1,
    cancelled: 0,
    stopped: 1,
    shared: 1,
  };
  const own = await mount(<DashboardHeader stats={stats} opens />);
  await own.unmount();
  assert.equal(layoutHint(STAT_CELLS_KEY), 7);
  const other = await mount(<DashboardHeader stats={{ ...stats, shared: 0 }} opens={false} />);
  await other.unmount();
  assert.equal(layoutHint(STAT_CELLS_KEY), 7);
});

void test("only the range that the admin page opens on sets the bones of the next visit", async () => {
  const { container, unmount } = await mount(<AdminDashboard active />);
  await settle();
  assert.equal(layoutHint("admin-dashboard:failures"), 30);
  const week = [...container.querySelectorAll<HTMLElement>('[role="radio"]')].find(
    (choice) => choice.textContent === msg("dashboard.admin.range_days", { days: 7 }),
  );
  assert.ok(week, "a choice for 7 days");
  await React.act(async () => week.click());
  await settle();
  assert.match(container.textContent ?? "", /stage-6/);
  assert.doesNotMatch(container.textContent ?? "", /stage-7/);
  assert.equal(layoutHint("admin-dashboard:failures"), 30);
  await unmount();
});
