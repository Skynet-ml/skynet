/*
 * node --test cannot load .tsx, so usage-tab-wait.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { layoutHint, resetLayoutHintsForTests } from "@/shared/lib/layout-hint";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { expectedWait } from "@/shared/lib/wait-estimate";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLIFrameElement: dom.window.HTMLIFrameElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  location: dom.window.location,
  history: dom.window.history,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  // A Node BroadcastChannel with a listener keeps the process alive after the tests.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = ((query: string) => ({
  matches: false,
  media: query,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
  onchange: null,
  dispatchEvent: () => false,
})) as never;
Object.assign(globalThis, { matchMedia: dom.window.matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
const setLocalMode = (localMode: boolean) =>
  Object.assign(dom.window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode } });
setLocalMode(true);

/** The usage reads in flight, oldest first. */
const reads: Array<{ path: string; answer: (status?: number) => Promise<void> }> = [];
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const usage = {
  start: "",
  end: "",
  billed_cents: 0,
  runs: 0,
  by_day: [],
  by_model: [] as unknown[],
  entries: [],
};
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const path = new URL(String(input), "https://example.test").pathname;
  if (path.endsWith("/billing/usage")) {
    return new Promise<Response>((resolve) =>
      reads.push({
        path,
        answer: async (status = 200) => {
          resolve(json(usage, status));
          await settle();
        },
      }),
    );
  }
  if (path === "/local/hosted-link/status") return json({ linked: true });
  if (path === "/local/hosted-link/whoami")
    return json({ name: "Test User", email: "t@example.test" });
  if (path.endsWith("/billing/wallet")) return json({ balance_cents: 0, usage: [] });
  return json({ detail: "not found" }, 404);
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { LocaleProvider } = await import("@/shared/providers");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");
const { writeResourcePick } = await import("@/shared/lib/resource-mode");
const { loadLinkedAccount } = await import("@/shared/hooks/use-linked-account");
const { BalanceProvider } = await import("../providers/balance-provider");
const { UsageTab } = await import("./UsageTab");

// `useWait` measures with these two clocks, so a test moves both.
let skipped = 0;
const [realNow, realDate] = [performance.now.bind(performance), Date.now.bind(Date)];
mock.method(performance, "now", () => realNow() + skipped);
mock.method(Date, "now", () => realDate() + skipped);

// Linked, so the tab opens on the web account.
await loadLinkedAccount();

beforeEach(() => {
  resetLayoutHintsForTests();
  reads.length = 0;
});
after(() => dom.window.close());

/** Let fetches settle and flush React work. */
async function settle() {
  await React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
}

/** Render the tab and wait for its last first read: a wallet that loads starts the read again. */
async function withTab(steps: (container: HTMLElement) => Promise<void>) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider
        session={{ user: { name: "Test User", email: "t@example.test" }, expires: "2099-01-01" }}
        refetchOnWindowFocus={false}
      >
        <BalanceProvider>
          <LocaleProvider initialLocale="en">
            <TooltipProvider>
              <UsageTab />
            </TooltipProvider>
          </LocaleProvider>
        </BalanceProvider>
      </SessionProvider>,
    ),
  );
  for (let i = 0; i < 5; i++) await settle();
  try {
    await steps(container);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

/** Seconds, so the time that the test itself takes does not count. */
const learned = (period: number) => {
  const ms = expectedWait(`billing-usage:${period}`);
  return ms === null ? null : Math.floor(ms / 1000);
};

void test("a read teaches its time for its own period, from its own start", async () => {
  await withTab(async (container) => {
    skipped += 20_000;
    const month = [...container.querySelectorAll<HTMLElement>('[role="radio"]')].find(
      (button) => button.textContent === msg("localUsage.period.30"),
    );
    assert.ok(month, `a choice for 30 days in: ${container.textContent}`);
    await React.act(async () => month.click());
    await settle();
    skipped += 5000;
    await reads.at(-1)!.answer();
    assert.equal(learned(30), 5);
    assert.equal(learned(7), null);
  });
});

void test("a switch to Local during a read teaches nothing", async () => {
  try {
    await withTab(async () => {
      assert.match(reads.at(-1)!.path, /hosted/);
      skipped += 5000;
      await React.act(async () => writeResourcePick("local"));
      await settle();
      assert.equal(learned(7), null);
    });
  } finally {
    writeResourcePick("hosted");
  }
});

void test("a read that falls back to the wallet's own entries teaches nothing", async () => {
  setLocalMode(false);
  try {
    await withTab(async (container) => {
      skipped += 5000;
      await reads.at(-1)!.answer(404);
      assert.equal(container.querySelector('[role="alert"]'), null);
      assert.equal(learned(7), null);
    });
  } finally {
    setLocalMode(true);
  }
});

void test("only the period that the tab opens on sets the bones of the next visit", async () => {
  const models = (count: number) =>
    Array.from({ length: count }, (_, i) => ({ model: `model-${i}`, runs: 1, billed_cents: 1 }));
  const stored = () => layoutHint("usage:models:hosted");
  try {
    await withTab(async (container) => {
      const choose = async (period: 7 | 30) => {
        const radio = [...container.querySelectorAll<HTMLElement>('[role="radio"]')].find(
          (button) => button.textContent === msg(`localUsage.period.${period}`),
        );
        assert.ok(radio);
        await React.act(async () => radio.click());
        await settle();
      };
      usage.by_model = models(2);
      await reads.at(-1)!.answer();
      assert.equal(stored(), 2);
      await choose(30);
      usage.by_model = models(6);
      await reads.at(-1)!.answer();
      assert.equal(stored(), 2);
      // The 30-day answer is still on screen while the 7-day read runs.
      await choose(7);
      assert.equal(stored(), 2);
      usage.by_model = models(1);
      await reads.at(-1)!.answer();
      assert.equal(stored(), 1);
    });
  } finally {
    usage.by_model = [];
  }
});
