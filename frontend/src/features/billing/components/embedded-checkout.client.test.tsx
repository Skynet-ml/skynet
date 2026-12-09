/*
 * node --test cannot load .tsx, so embedded-checkout.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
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
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLIFrameElement: dom.window.HTMLIFrameElement,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

const calls: Array<{ path: string; method: string; body: unknown }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  calls.push({
    path,
    method: init?.method ?? "GET",
    body: JSON.parse(String(init?.body ?? "null")),
  });
  return new Response(JSON.stringify({ client_secret: "cs_x", publishable_key: "pk_test_x" }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { createEmbeddedCheckout } = await import("@/shared/lib/api");
const { EmbeddedCheckoutDialog } = await import("./EmbeddedCheckoutDialog");

after(() => dom.window.close());

void test("the desktop app asks the web account for the in-app checkout", async () => {
  calls.length = 0;
  const session = await createEmbeddedCheckout({ packId: "starter" });
  assert.deepEqual(session, { client_secret: "cs_x", publishable_key: "pk_test_x" });
  await createEmbeddedCheckout({ cents: 1500 });
  assert.deepEqual(calls, [
    {
      path: `/local/hosted/billing/embedded-checkout`,
      method: "POST",
      body: { pack_id: "starter" },
    },
    { path: `/local/hosted/billing/embedded-checkout`, method: "POST", body: { cents: 1500 } },
  ]);
});

void test("the checkout dialog shows its title and form slot, and Escape closes it", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  let closed = 0;
  try {
    await React.act(async () =>
      root.render(
        <EmbeddedCheckoutDialog
          session={{ clientSecret: "cs_x", publishableKey: "pk_test_x" }}
          onClose={() => (closed += 1)}
          onComplete={() => {}}
        />,
      ),
    );
    const dialog = document.querySelector('[role="dialog"]');
    assert.ok(dialog, "no dialog");
    assert.equal(dialog.querySelector("h2")?.textContent, "Add funds");
    assert.equal(dialog.querySelector('[data-testid="embedded-checkout"]') !== null, true);
    await React.act(async () => {
      dialog.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
    assert.equal(closed, 1);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

/** Render the dialog for `publishableKey` and count its onClose calls. */
async function renderDialog(publishableKey: string) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const state = { closed: 0 };
  await React.act(async () =>
    root.render(
      <EmbeddedCheckoutDialog
        session={{ clientSecret: "cs_x", publishableKey }}
        onClose={() => (state.closed += 1)}
        onComplete={() => {}}
      />,
    ),
  );
  return {
    state,
    async cleanup() {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("a click outside the checkout dialog does not close it", async () => {
  const view = await renderDialog("pk_test_outside");
  try {
    // Radix starts to listen for outside pointerdown one tick after the dialog opens.
    await React.act(async () => new Promise((r) => setTimeout(r, 20)));
    await React.act(async () => {
      document.body.dispatchEvent(new dom.window.MouseEvent("pointerdown", { bubbles: true }));
      document.body.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    });
    assert.equal(view.state.closed, 0);
    assert.equal(document.querySelector('[role="dialog"]') !== null, true);
  } finally {
    await view.cleanup();
  }
});

void test("the checkout dialog closes when Stripe.js fails to load", async () => {
  const view = await renderDialog("pk_test_fail");
  try {
    // loadStripe tries the script twice before it gives up; fail each script tag it adds.
    const end = Date.now() + 3000;
    while (view.state.closed === 0 && Date.now() < end) {
      await React.act(async () => {
        document
          .querySelector('script[src^="https://js.stripe.com"]')
          ?.dispatchEvent(new dom.window.Event("error"));
        await new Promise((r) => setTimeout(r, 10));
      });
    }
    assert.equal(view.state.closed, 1);
  } finally {
    await view.cleanup();
  }
});

let createPage: (options: { clientSecret: string }) => Promise<unknown> = async () => null;

/**
 * Put a fake Stripe.js on window; loadStripe uses it instead of a script tag.
 * loadStripe keeps the first Stripe it finds, so each test swaps only `createPage`.
 */
function fakeStripe(create: typeof createPage) {
  createPage = create;
  (dom.window as unknown as { Stripe: unknown }).Stripe ??= Object.assign(
    () => ({
      createEmbeddedCheckoutPage: (options: { clientSecret: string }) => createPage(options),
    }),
    { version: "endive" },
  );
}

// Runs after the failed load above, with the same key, so it also checks that a failed load does not stick.
void test("the form mounts in its slot after a failed load, and closing destroys it", async () => {
  const page = { mountedIn: null as Element | null, destroyed: 0, secret: "" };
  fakeStripe(async (options) => {
    page.secret = options.clientSecret;
    return {
      mount: (el: Element) => (page.mountedIn = el),
      destroy: () => (page.destroyed += 1),
    };
  });
  const view = await renderDialog("pk_test_fail");
  try {
    const end = Date.now() + 3000;
    while (!page.mountedIn && Date.now() < end) {
      await React.act(async () => new Promise((r) => setTimeout(r, 10)));
    }
    assert.equal(page.secret, "cs_x");
    assert.equal(page.mountedIn, document.querySelector('[data-testid="embedded-checkout"]'));
    assert.equal(view.state.closed, 0);
  } finally {
    await view.cleanup();
  }
  assert.equal(page.destroyed, 1);
});

void test("a session that Stripe refuses closes the dialog", async () => {
  fakeStripe(async () => {
    throw new Error("expired client secret");
  });
  const view = await renderDialog("pk_test_refused");
  try {
    const end = Date.now() + 3000;
    while (view.state.closed === 0 && Date.now() < end) {
      await React.act(async () => new Promise((r) => setTimeout(r, 10)));
    }
    assert.equal(view.state.closed, 1);
  } finally {
    await view.cleanup();
  }
});

void test("a quick close and reopen makes the second form only after the first is gone", async () => {
  const events: string[] = [];
  let finishFirst = () => {};
  fakeStripe(async (options) => {
    events.push(`create ${options.clientSecret}`);
    if (events.length === 1) await new Promise<void>((r) => (finishFirst = r));
    return {
      mount: () => events.push(`mount ${options.clientSecret}`),
      destroy: () => events.push(`destroy ${options.clientSecret}`),
    };
  });
  const first = await renderDialog("pk_test_race");
  const tick = () => React.act(async () => new Promise((r) => setTimeout(r, 10)));
  await tick();
  await first.cleanup();
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <EmbeddedCheckoutDialog
        session={{ clientSecret: "cs_y", publishableKey: "pk_test_race" }}
        onClose={() => {}}
        onComplete={() => {}}
      />,
    ),
  );
  try {
    await tick();
    assert.deepEqual(events, ["create cs_x"], "the second form waits for the first");
    finishFirst();
    const end = Date.now() + 3000;
    while (!events.includes("mount cs_y") && Date.now() < end) await tick();
    assert.deepEqual(events, ["create cs_x", "destroy cs_x", "create cs_y", "mount cs_y"]);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
