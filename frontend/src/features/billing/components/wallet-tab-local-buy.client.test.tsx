/*
 * node --test cannot load .tsx, so wallet-tab-local-buy.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, mock, test } from "node:test";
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
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

// A fake Stripe.js: loadStripe reuses window.Stripe, and the dialog asks it for the checkout page.
let checkoutOptions: { clientSecret?: string; onComplete?: () => void } | null = null;
let stripeRefuses = false;
const fakeStripe = Object.assign(
  () => ({
    createEmbeddedCheckoutPage: async (options: typeof checkoutOptions) => {
      if (stripeRefuses) throw new Error("refused");
      checkoutOptions = options;
      return { mount() {}, unmount() {}, destroy() {} };
    },
  }),
  { version: "endive" },
);
(dom.window as unknown as { Stripe: unknown }).Stripe = fakeStripe;

const opened: string[] = [];
dom.window.open = ((url: string) => {
  opened.push(url);
  return null;
}) as never;

const calls: Array<{ path: string; method: string; body: unknown }> = [];
let hostedCents = 1000;
let cards: unknown[] = [];
let hostedWalletStatus = 200;
/** Holds the web wallet's answer until it resolves. */
let holdHosted: Promise<void> | null = null;
/** Holds the answer of a path until it resolves. */
const holds = new Map<string, Promise<void>>();
let checkoutStatus = 200;
let checkoutCode = "billing.not_configured";
const savedKey = {
  id: "key-1",
  provider: "openai",
  label: null,
  last4: "0001",
  api_base: "https://gateway.example/v1",
  status: "verified",
  added_at: "2026-01-01T00:00:00Z",
  disabled: false,
  sort_order: 0,
};
// A key from before keys were checked on save: runs refuse it until it verifies.
const staleKey = { ...savedKey, id: "key-2", last4: "0002", status: "unverified", sort_order: 1 };
const routingFor = (id: string, mode = "prefer") => ({
  id,
  mode,
  is_fallback: false,
  allowed_models: null,
});
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const wallet = (cents: number) => ({ balance_cents: cents, usage: [] });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "https://example.test").pathname;
  const method = init?.method ?? "GET";
  calls.push({ path, method, body: JSON.parse(String(init?.body ?? "null")) });
  await holds.get(path);
  switch (path) {
    case "/billing/wallet":
      return json(wallet(1_000_000));
    case "/local/hosted-link/status":
      return json({ linked: true });
    case "/local/hosted/billing/wallet":
      await holdHosted;
      return hostedWalletStatus === 200
        ? json(wallet(hostedCents))
        : json({ detail: "down" }, hostedWalletStatus);
    case "/local/hosted/billing/profile":
      return json({
        available: true,
        has_customer: false,
        email: null,
        name: null,
        phone: null,
        address: {
          line1: null,
          line2: null,
          city: null,
          state: null,
          postal_code: null,
          country: null,
        },
        payment_methods: cards,
      });
    case "/local/hosted/billing/transactions":
      return json({ available: true, entries: [] });
    case "/local/hosted/billing/embedded-checkout":
      return checkoutStatus === 200
        ? json({ client_secret: "cs_local", publishable_key: "pk_test_local" })
        : json({ code: checkoutCode, detail: "no form" }, checkoutStatus);
    case "/billing/byok/keys":
      return json({ keys: [savedKey, staleKey] });
    case "/account/byok-routing":
      return json({ keys: [routingFor("key-1"), routingFor("key-2")] });
    case "/billing/byok/keys/key-1/routing":
      return json(routingFor("key-1", (init?.body && JSON.parse(String(init.body)).mode) || "prefer"));
    case "/billing/byok/keys/key-2/verify":
      return json({ ...staleKey, status: "verified" });
    case "/billing/byok/openrouter/oauth/finish":
      return new Response(null, { status: 204 });
    case "/billing/byok/models":
      return json({ providers: [], models: [] });
    default:
      return json({ detail: "not found" }, 404);
  }
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { ToastContainer } = await import("react-toastify");
const { LocaleProvider } = await import("@/shared/providers");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");
const { BalanceProvider } = await import("../providers/balance-provider");
const { WalletTab } = await import("./WalletTab");
const { ByokKeysProvider } = await import("../providers/byok-provider");
const { ByokKeysSection } = await import("./ByokKeysSection");
const { cachedByokCatalog, getByokModelCatalog } = await import("@/shared/lib/model-catalog");

after(() => dom.window.close());

/** Flush React work and let fetches settle, outside act for real timers. */
async function settle(ms = 30) {
  await new Promise((r) => setTimeout(r, ms));
  await React.act(async () => {});
}

/** Poll until `check` holds or the time runs out. */
async function waitFor(check: () => boolean, what: string, ms = 4000) {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) assert.fail(`timed out waiting for ${what}`);
    await settle();
  }
}

const count = (path: string, method = "GET") =>
  calls.filter((c) => c.path === path && c.method === method).length;
const dialog = () => document.querySelector('[role="dialog"]');
const toastText = () => document.querySelector(".Toastify")?.textContent ?? "";

/** Render the wallet tab in the Mac app. */
async function renderTab() {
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
              <WalletTab />
              <ToastContainer />
            </TooltipProvider>
          </LocaleProvider>
        </BalanceProvider>
      </SessionProvider>,
    ),
  );
  return {
    container,
    async cleanup() {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

/** Render the wallet tab, wait for the linked balance, then click Buy. */
async function renderAndBuy() {
  const view = await renderTab();
  const buy = () =>
    view.container.querySelector<HTMLButtonElement>('[data-telemetry="wallet-buy-credits"]');
  await waitFor(() => buy() !== null, "the buy button");
  calls.length = 0;
  await React.act(async () => buy()!.click());
  return view;
}

void test("the first wallet read shows bones, and no buy form after an unlinked visit", async () => {
  const { rememberLayout } = await import("@/shared/lib/layout-hint");
  const { LINK_NEEDED_KEY } = await import("../providers/balance-provider");
  const addFunds = msg("billing.action.add_funds");
  for (const unlinked of [false, true]) {
    rememberLayout(LINK_NEEDED_KEY, unlinked);
    let release = () => {};
    holdHosted = new Promise((resolve) => (release = resolve));
    const view = await renderTab();
    try {
      await settle();
      assert.ok(view.container.querySelector(".react-loading-skeleton"), "a bone for the balance");
      assert.equal(view.container.textContent!.includes("—"), false);
      assert.equal(view.container.textContent!.includes(addFunds), !unlinked);
      release();
      await waitFor(() => view.container.textContent!.includes(addFunds), "the buy form");
    } finally {
      release();
      holdHosted = null;
      await view.cleanup();
    }
  }
});

void test("the wallet tab shows one loader until its last first read ends", async () => {
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  const all = ["wallet", "profile", "transactions"];
  for (const paths of [...all.map((path) => [path]), all]) {
    // Each round starts with no learned time.
    dom.window.localStorage.clear();
    resetLayoutHintsForTests();
    const releases = paths.map((path) => {
      let release = () => {};
      holds.set(`/local/hosted/billing/${path}`, new Promise((resolve) => (release = resolve)));
      return release;
    });
    const view = await renderTab();
    const lines = () => view.container.querySelectorAll("[role=progressbar]").length;
    try {
      await settle();
      assert.equal(lines(), 0, `${paths}: no line at first`);
      const realNow = performance.now.bind(performance);
      mock.method(performance, "now", () => realNow() + 6000);
      await React.act(() => new Promise((done) => setTimeout(done, 600)));
      assert.equal(lines(), 1, `${paths}: one line`);
      const loader = view.container.querySelector("[data-slow-load]")!;
      const tab = view.container.querySelector("[data-setup=wallet]")!.parentElement;
      // The stylesheet hides the siblings of the loader, so it must sit beside every section.
      assert.equal(loader.parentElement, tab, `${paths}: the loader covers the tab`);
      for (const release of releases.slice(0, -1)) {
        release();
        await settle();
        assert.equal(lines(), 1, `${paths}: the line stays for the last read`);
      }
      releases.at(-1)!();
      await waitFor(() => lines() === 0, `the end of the ${paths} line`);
    } finally {
      mock.restoreAll();
      for (const release of releases) release();
      holds.clear();
      await view.cleanup();
    }
  }
});

void test("a Mac buy asks the web account for the in-app form and opens it", async () => {
  checkoutStatus = 200;
  const startHref = dom.window.location.href;
  const view = await renderAndBuy();
  try {
    await waitFor(() => dialog() !== null, "the checkout dialog");
    assert.deepEqual(
      calls.filter((c) => c.method === "POST"),
      [
        {
          path: "/local/hosted/billing/embedded-checkout",
          method: "POST",
          body: { pack_id: "plus" },
        },
      ],
    );
    assert.equal(
      calls.some((c) => c.path.endsWith("/billing/checkout")),
      false,
    );
    assert.equal(dom.window.location.href, startHref);
    assert.equal(opened.length, 0);
    await waitFor(() => checkoutOptions?.clientSecret === "cs_local", "the Stripe checkout page");
  } finally {
    await view.cleanup();
  }
});

void test("a finished payment closes the form, toasts, and polls the web wallet until it moves", async () => {
  checkoutStatus = 200;
  hostedCents = 1000;
  checkoutOptions = null;
  const view = await renderAndBuy();
  try {
    await waitFor(() => checkoutOptions?.onComplete !== undefined, "the Stripe checkout page");
    calls.length = 0;
    await React.act(async () => checkoutOptions!.onComplete!());
    assert.equal(dialog() === null, true, "the dialog closes");
    await waitFor(
      () => toastText().includes(msg("billing.upgrade.success_toast")),
      "the success toast",
    );
    // The first poll sees the old balance; the webhook lands before the next one.
    await waitFor(() => count("/local/hosted/billing/wallet") >= 1, "the first hosted poll");
    hostedCents = 3000;
    await waitFor(() => view.container.textContent!.includes("$30.00"), "the new balance", 5000);
    assert.ok(count("/local/hosted/billing/wallet") >= 2, "polls the web wallet again");
  } finally {
    await view.cleanup();
  }
});

void test("a hosted API without the in-app form sends the buyer to web billing", async () => {
  checkoutStatus = 503;
  opened.length = 0;
  const view = await renderAndBuy();
  try {
    await waitFor(() => opened.length > 0, "the web billing page");
    assert.match(opened[0]!, /settings=billing/);
    await settle();
    assert.equal(dialog() === null, true, "no dialog");
    assert.equal(toastText().includes(msg("billing.checkout.error")), false, "no error toast");
  } finally {
    await view.cleanup();
    checkoutStatus = 200;
  }
});

void test("an older hosted API with no in-app form route sends the buyer to web billing", async () => {
  checkoutStatus = 404;
  opened.length = 0;
  const view = await renderAndBuy();
  try {
    await waitFor(() => opened.length > 0, "the web billing page");
    assert.match(opened[0]!, /settings=billing/);
    await settle();
    assert.equal(dialog() === null, true, "no dialog");
    assert.equal(toastText().includes(msg("billing.checkout.error")), false, "no error toast");
  } finally {
    await view.cleanup();
    checkoutStatus = 200;
  }
});

void test("an unreachable hosted API shows an error and opens no web page", async () => {
  checkoutStatus = 503;
  checkoutCode = "hosted_link.unreachable";
  opened.length = 0;
  const view = await renderAndBuy();
  try {
    await waitFor(() => toastText().includes(msg("billing.checkout.error")), "the error toast");
    assert.deepEqual(opened, [], "no web billing page");
    assert.equal(dialog() === null, true, "no dialog");
  } finally {
    await view.cleanup();
    checkoutStatus = 200;
    checkoutCode = "billing.not_configured";
  }
});

void test("closing the form with Escape polls the wallet until the late credit shows", async () => {
  checkoutStatus = 200;
  hostedCents = 1000;
  const view = await renderAndBuy();
  try {
    await waitFor(() => dialog() !== null, "the checkout dialog");
    await settle();
    calls.length = 0;
    await React.act(async () => {
      dialog()!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
    assert.equal(dialog() === null, true, "the dialog closes");
    await waitFor(() => count("/local/hosted/billing/wallet") >= 1, "the first hosted poll");
    // The webhook of a payment that finished as the form closed lands after the first read.
    hostedCents = 4000;
    await waitFor(() => view.container.textContent!.includes("$40.00"), "the late credit", 5000);
  } finally {
    await view.cleanup();
  }
});

void test("only a payment that lands teaches how long the credit takes", async () => {
  const { layoutHint } = await import("@/shared/lib/layout-hint");
  const learned = () => layoutHint<number[]>("wait:billing-sync")?.length ?? 0;
  const before = learned();
  const realTimeout = dom.window.setTimeout;
  // The eight polls end in about 2 s instead of 12 s.
  dom.window.setTimeout = ((run: () => void, ms?: number) =>
    realTimeout.call(dom.window, run, ms === 1500 ? 250 : ms)) as never;
  try {
    for (const lands of [false, true]) {
      hostedCents = 1000;
      checkoutOptions = null;
      const view = await renderAndBuy();
      const syncing = () => view.container.querySelector(".animate-pulse") !== null;
      try {
        await waitFor(() => checkoutOptions?.onComplete !== undefined, "the Stripe checkout page");
        await React.act(async () => checkoutOptions!.onComplete!());
        await waitFor(syncing, "the sync");
        await settle(1200);
        if (lands) hostedCents = 5000;
        await waitFor(() => !syncing(), "the end of the sync", 10_000);
        assert.equal(learned() - before, lands ? 1 : 0, lands ? "landed" : "timed out");
      } finally {
        await view.cleanup();
      }
    }
  } finally {
    dom.window.setTimeout = realTimeout;
  }
});

void test("a failed wallet read while the form is open keeps the form", async () => {
  checkoutStatus = 200;
  checkoutOptions = null;
  const view = await renderAndBuy();
  try {
    await waitFor(() => checkoutOptions?.clientSecret === "cs_local", "the Stripe checkout page");
    calls.length = 0;
    hostedWalletStatus = 500;
    // Coming back to the window reads the web wallet again.
    await React.act(async () => {
      dom.window.dispatchEvent(new dom.window.Event("focus"));
    });
    await waitFor(() => count("/local/hosted/billing/wallet") >= 1, "the refocus read");
    await settle(100);
    assert.equal(dialog() !== null, true, "the form stays open");
  } finally {
    hostedWalletStatus = 200;
    await view.cleanup();
  }
});

void test("a form that Stripe refuses closes with an error and does not poll the wallet", async () => {
  checkoutStatus = 200;
  stripeRefuses = true;
  const view = await renderAndBuy();
  try {
    await waitFor(() => toastText().includes(msg("billing.checkout.error")), "the error toast");
    assert.equal(dialog() === null, true, "the dialog closes");
    calls.length = 0;
    await settle(1500);
    assert.equal(count("/local/hosted/billing/wallet"), 0, "no wallet poll");
  } finally {
    stripeRefuses = false;
    await view.cleanup();
  }
});

/** Render the Providers key list and wait until both saved keys show. */
async function renderKeys() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <SessionProvider
        session={{ user: { name: "Test User", email: "t@example.test" }, expires: "2099-01-01" }}
        refetchOnWindowFocus={false}
      >
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <ByokKeysProvider>
              <ByokKeysSection />
            </ByokKeysProvider>
            <ToastContainer />
          </TooltipProvider>
        </LocaleProvider>
      </SessionProvider>,
    ),
  );
  await waitFor(
    () => container.querySelectorAll("[data-key-id]").length === 2,
    "the two saved keys",
  );
  return {
    card: (id: string) => container.querySelector<HTMLElement>(`[data-key-id="${id}"]`)!,
    async cleanup() {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("a saved key routing change drops the picker's cached key catalog", async () => {
  const view = await renderKeys();
  try {
    const modeLabel = `${msg("settings.keys.routing")}: ${msg("settings.keys.mode.prefer")}`;
    const trigger = () =>
      view.card("key-1").querySelector<HTMLButtonElement>(`button[aria-label="${modeLabel}"]`);
    await waitFor(() => trigger() !== null, "the routing mode menu");
    await getByokModelCatalog();
    assert.notEqual(cachedByokCatalog(), null);
    await React.act(async () => {
      trigger()!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      );
    });
    const required = () =>
      [...document.querySelectorAll<HTMLElement>('[role="menuitemradio"]')].find(
        (item) => item.textContent === msg("settings.keys.mode.required"),
      );
    await waitFor(() => required() !== undefined, "the mode menu");
    await React.act(async () => required()!.click());
    await waitFor(() => count("/billing/byok/keys/key-1/routing", "PATCH") === 1, "the save");
    assert.deepEqual(
      calls.find((c) => c.path === "/billing/byok/keys/key-1/routing")?.body,
      { mode: "required" },
    );
    await waitFor(() => cachedByokCatalog() === null, "the catalog to drop after the key change");
  } finally {
    await view.cleanup();
  }
});

void test("a key that is not verified shows its status and re-checks it on demand", async () => {
  const view = await renderKeys();
  try {
    const verify = (id: string) =>
      [...view.card(id).querySelectorAll<HTMLButtonElement>("button")].find(
        (b) => (b.getAttribute("aria-label") ?? b.textContent) === msg("settings.keys.verify"),
      );
    assert.equal(verify("key-1"), undefined, "a verified key shows no re-check");
    assert.match(view.card("key-2").textContent ?? "", new RegExp(msg("settings.keys.unverified")));
    await React.act(async () => verify("key-2")!.click());
    await waitFor(() => count("/billing/byok/keys/key-2/verify", "POST") === 1, "the re-check");
    await waitFor(() => verify("key-2") === undefined, "the badge to clear");
    assert.doesNotMatch(
      view.card("key-2").textContent ?? "",
      new RegExp(msg("settings.keys.unverified")),
    );
    await waitFor(() => toastText().includes(msg("settings.keys.verified")), "the toast");
  } finally {
    await view.cleanup();
  }
});

void test("a finished OpenRouter sign-in says the key is saved, not that it is verified", async () => {
  window.history.replaceState(null, "", "/#oauth_flow=openrouter&oauth_state=s1&oauth_code=c1");
  const view = await renderKeys();
  try {
    await waitFor(
      () => count("/billing/byok/openrouter/oauth/finish", "POST") === 1,
      "the finish call",
    );
    await waitFor(() => toastText().includes(msg("settings.keys.saved_toast")), "the toast");
    assert.ok(!toastText().includes(msg("settings.keys.verified_toast")));
    assert.equal(window.location.hash, "", "the code is cleared from the address");
  } finally {
    await view.cleanup();
  }
});

// Last: with no baseline the poll runs its whole budget, after this test ends.
void test("a payment after a failed wallet read keeps polling until the credit shows", async () => {
  checkoutStatus = 200;
  hostedCents = 1000;
  checkoutOptions = null;
  const view = await renderAndBuy();
  try {
    await waitFor(() => checkoutOptions?.onComplete !== undefined, "the Stripe checkout page");
    hostedWalletStatus = 500;
    await React.act(async () => {
      dom.window.dispatchEvent(new dom.window.Event("focus"));
    });
    await waitFor(() => !view.container.textContent!.includes("$10.00"), "the wallet to go away");
    hostedWalletStatus = 200;
    calls.length = 0;
    await React.act(async () => checkoutOptions!.onComplete!());
    // The first poll sees the old balance; the webhook lands before the next one.
    await waitFor(() => count("/local/hosted/billing/wallet") >= 1, "the first hosted poll");
    hostedCents = 5000;
    await waitFor(() => view.container.textContent!.includes("$50.00"), "the new balance", 5000);
  } finally {
    hostedWalletStatus = 200;
    await view.cleanup();
  }
});

void test("a card expiry shows its error on Enter, and again for the next card", async () => {
  const card = { type: "card", brand: "visa", exp_month: 4, is_default: false, holder_name: "T" };
  cards = [
    { ...card, id: "pm_a", last4: "1111", exp_year: new Date().getFullYear() + 2 },
    { ...card, id: "pm_b", last4: "2222", exp_year: 2020 },
  ];
  const env = (dom.window as unknown as { __APP_ENV__: { localMode: boolean } }).__APP_ENV__;
  const { container, cleanup } = await renderAndBuy();
  try {
    await waitFor(() => dialog() !== null, "the payment form");
    const escape = () =>
      React.act(async () => {
        document.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
        );
      });
    await escape();
    await waitFor(() => dialog() === null, "the payment form to close");
    // The Mac app edits cards in the browser; the web account has the card dialog.
    env.localMode = false;
    const edit = async (last4: string) => {
      const label = (el: Element) => el.getAttribute("aria-label") ?? "";
      const find = () =>
        [...container.querySelectorAll<HTMLButtonElement>("button")].find(
          (el) => label(el).startsWith(msg("billing.payment_methods.edit")) && label(el).includes(last4),
        );
      await waitFor(() => find() !== undefined, `the edit button of ${last4}`);
      await React.act(async () => find()!.click());
      await waitFor(() => document.querySelector("#payment-method-month") !== null, "the card dialog");
    };
    const month = () => document.querySelector<HTMLInputElement>("#payment-method-month")!;
    const invalid = () => month().getAttribute("aria-invalid");
    const typeMonth = (value: string) =>
      React.act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
          month(),
          value,
        );
        month().dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
    await edit("1111");
    await typeMonth("13");
    assert.equal(invalid(), null, "the user still types");
    await React.act(async () => {
      month().dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    assert.equal(invalid(), "true");
    await typeMonth("14");
    assert.equal(invalid(), null);
    await escape();
    await waitFor(() => dialog() === null, "the card dialog to close");
    await edit("2222");
    assert.equal(invalid(), "true", "the expired card shows why Save is off");
  } finally {
    cards = [];
    env.localMode = true;
    await cleanup();
  }
});

void test("an own amount out of the range shows the range", async () => {
  const view = await renderTab();
  const field = () =>
    view.container.querySelector<HTMLInputElement>(
      `[aria-label="${msg("billing.plans.topup.custom_amount_aria")}"]`,
    );
  const type = (value: string) =>
    React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field(), value);
      field()!.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  const range = "Enter an amount from $5 to ";
  try {
    await waitFor(() => field() !== null, "the amount field");
    assert.equal(view.container.textContent!.includes(range), false);
    await type("3");
    assert.ok(view.container.textContent!.includes(range));
    await type("30");
    assert.equal(view.container.textContent!.includes(range), false);
  } finally {
    await view.cleanup();
  }
});
