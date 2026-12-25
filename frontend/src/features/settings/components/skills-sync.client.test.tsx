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
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

/** One row of the preview. */
function skill(name: string, secret = false) {
  return { name, digest: `digest-${name}`, secret };
}

/** The state of a sync that is on. */
function running(more: Record<string, unknown> = {}) {
  return {
    on: true,
    syncing: false,
    synced_at: null,
    error: null,
    waiting: [],
    skipped: [],
    copies: [],
    ...more,
  };
}

// eslint-disable-next-line no-restricted-syntax -- a skill name is user content, not interface text
const HEBREW = "פריסה";
let state: Record<string, unknown> = { on: false };
let preview: { status: number; body: unknown } = {
  status: 200,
  body: { send: [skill("deploy"), skill(HEBREW, true)], skipped: [] },
};
let stateStatus = 200;
const requests: Array<{ call: string; body: unknown }> = [];
/** The changes, without the reads. */
const changes = () => requests.filter(({ call }) => !call.startsWith("GET"));
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input));
  const method = init?.method ?? "GET";
  const answer = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  requests.push({
    call: `${method} ${pathname}`,
    body: init?.body ? JSON.parse(String(init.body)) : null,
  });
  if (!pathname.startsWith("/local/skills-sync")) throw new Error(`unexpected ${pathname}`);
  if (pathname.endsWith("/preview")) return answer(preview.body, preview.status);
  if (method === "PUT")
    state = (JSON.parse(String(init!.body)) as { on: boolean }).on ? running() : { on: false };
  return answer(state, method === "GET" ? stateStatus : 200);
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { ToastContainer } = await import("react-toastify");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { SkillsSync } = await import("./SkillsSync");
const { forgetResource } = await import("@/shared/hooks/use-cached-resource");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};
const text = () => document.body.textContent!;
const SWITCH = msg("settings.skills.sync.label");
const CONFIRM = msg("settings.skills.sync.turn_on");
const checked = () => button(SWITCH)!.getAttribute("aria-checked");

/** Mount the row with a first state, run `body`, and unmount it. */
async function withSync(first: Record<string, unknown>, body: () => Promise<void>, status = 200) {
  state = first;
  stateStatus = status;
  requests.length = 0;
  forgetResource("local:skills-sync");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <SkillsSync />
          <ToastContainer />
        </LocaleProvider>,
      ),
    );
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

void test("the switch shows the list and sends nothing before the user confirms", () =>
  withSync({ on: false }, async () => {
    assert.equal(checked(), "false");
    assert.match(text(), /stored on Skynet's servers/);
    await click(SWITCH);
    assert.ok(text().includes("deploy") && text().includes(HEBREW));
    assert.equal(text().split(msg("settings.skills.sync.secret")).length, 2, "one marked skill");
    assert.equal(changes().length, 0);

    await click(msg("settings.security.macs.cancel"));
    assert.equal(changes().length, 0);
    assert.equal(checked(), "false");

    await click(SWITCH);
    await click(CONFIRM);
    // The marked skill is not approved by this answer; it waits for its own.
    assert.deepEqual(changes(), [
      { call: "PUT /local/skills-sync", body: { on: true, approved: [] } },
    ]);
    assert.equal(checked(), "true");
    assert.ok(!button(CONFIRM), "the dialog closed");

    await click(SWITCH);
    assert.deepEqual(changes().at(-1)!.body, { on: false, approved: [] });
    assert.equal(checked(), "false");
  }));

void test("a preview that fails turns nothing on", () =>
  withSync({ on: false }, async () => {
    const good = preview;
    preview = { status: 503, body: { detail: "down" } };
    await click(SWITCH);
    preview = good;
    assert.ok(!button(CONFIRM));
    assert.equal(changes().length, 0);
    assert.equal(checked(), "false");
    assert.ok(document.querySelector('[role="alert"]'));
  }));

void test("each waiting version is approved alone, with its exact digest", () =>
  withSync(
    running({
      waiting: [
        { name: "deploy", digest: "d1", side: "mac" },
        { name: HEBREW, digest: "d2", side: "web" },
      ],
    }),
    async () => {
      assert.match(text(), /deploy was not sent/);
      assert.match(text(), /Another device changed/);
      const waiting = state;
      await click("Send deploy anyway");
      assert.deepEqual(changes().at(-1)!.body, {
        on: true,
        approved: [{ name: "deploy", digest: "d1", side: "mac" }],
      });
      state = waiting;
      await React.act(async () => new Promise((done) => setTimeout(done, 3200)));
      await click(`Add ${HEBREW} to this Mac`);
      assert.deepEqual(changes().at(-1)!.body, {
        on: true,
        approved: [{ name: HEBREW, digest: "d2", side: "web" }],
      });
    },
  ));

void test("errors, skipped skills and kept copies are shown, and a copy comes back", () =>
  withSync(
    running({
      synced_at: new Date().toISOString(),
      error: "offline",
      skipped: [
        { name: "one", reason: "off" },
        { name: "two", reason: "web_off" },
        { name: "three", reason: "other" },
      ],
      copies: [
        {
          id: "c1",
          name: "old",
          side: "web",
          digest: "d1",
          trusted: true,
          kept_at: new Date().toISOString(),
        },
      ],
    }),
    async () => {
      assert.match(text(), /Last sync: /);
      assert.ok(text().includes(msg("settings.skills.sync.offline")));
      assert.match(text(), /one is off in the web chat, so it was not added/);
      assert.match(text(), /two is off only in the web chat. It is still active on this Mac/);
      assert.match(text(), /three did not sync/);
      assert.match(text(), /From the web, /);
      await click("Restore old");
      assert.ok(!/Another device changed/.test(text()));
      assert.deepEqual(changes().at(-1), {
        call: "POST /local/skills-sync/copies/c1/restore",
        body: {},
      });
    },
  ));

void test("a kept version of another device shows the warning and sends its exact digest", () =>
  withSync(
    running({
      copies: [
        {
          id: "c2",
          name: "deploy",
          side: "web",
          digest: "d2",
          trusted: false,
          kept_at: new Date().toISOString(),
        },
      ],
    }),
    async () => {
      assert.match(text(), /Another device changed deploy/);
      assert.ok(!button("Restore deploy"));
      await click("Add deploy to this Mac");
      assert.deepEqual(changes().at(-1), {
        call: "POST /local/skills-sync/copies/c2/restore",
        body: { approved: "d2" },
      });
    },
  ));

void test("a state that cannot be read shows a retry and no usable switch", () =>
  withSync(
    { on: false },
    async () => {
      assert.ok(text().includes(msg("settings.skills.sync.load_failed")));
      assert.ok(button(SWITCH)!.disabled);
      stateStatus = 200;
      await click(msg("settings.retry"));
      assert.ok(!text().includes(msg("settings.skills.sync.load_failed")));
      assert.ok(!button(SWITCH)!.disabled);
    },
    500,
  ));
