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

const calls: Array<{ call: string; args: unknown[] }> = [];
let state = "on";
/** The answer of the public price refresh; null is a failed request. */
let refreshed: { status: string; fetched_at: string; known_models: number } | null = null;
/** The answers of the engine's methods; a method without an answer fails. */
let engine: Record<string, (...args: never[]) => unknown> = {};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.replace(/^\/local\/engine\/(v1\/)?/, "");
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (path === "status") return json({ state });
  if (path === "/local/cli-usage/prices/refresh") return refreshed ? json(refreshed) : json({}, 502);
  const { args } = JSON.parse(String(init!.body)) as { args: never[] };
  calls.push({ call: path, args });
  const answer = engine[path];
  return answer ? json({ result: answer(...args) }) : json({ code: "failed", message: "no" }, 502);
}) as typeof fetch;
const changes = () => calls.filter(({ args }) => args.length > 0 && typeof args[0] === "object");
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { toast } = await import("react-toastify");
const { LoadNotice } = await import("@/features/keep-awake");
const { OwnPrices } = await import("./OwnPrices");
const { PublicPrices } = await import("./PublicPrices");
const { UsageAccess } = await import("./UsageAccess");
const { UsageSources } = await import("./UsageSources");
const { useLastCliUsage } = await import("@/features/local-usage");
const { formatRelativeTime } = await import("@/shared/lib/formatters");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].findLast(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};

const text = () => document.body.textContent!;
type Key = Parameters<typeof msg>[0];

/** Mount a node with a new engine answer book, run `body`, and unmount it. */
async function mounted(node: React.ReactNode, body: () => Promise<void>) {
  calls.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(<LocaleProvider initialLocale="en">{node}</LocaleProvider>),
    );
    await settle();
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

/** Type in the field with this label. */
async function type(label: Key, value: string) {
  const name = [...document.querySelectorAll("label")].find((node) => node.textContent === msg(label));
  assert.ok(name, `a field "${label}"`);
  const field = document.getElementById(name.htmlFor) as HTMLInputElement;
  const set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await React.act(async () => {
    set.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}
const PRICE = { input: 3, output: 15, cacheRead: null, cacheWrite: null };

void test("an own price is added, becomes another model's name, and goes away", async () => {
  let held: { prices: Array<{ model: string }>; names: Array<{ model: string; countAs: string }> } = {
    prices: [],
    names: [],
  };
  engine = {
    "usage/prices": () => held,
    "usage/setPrice": ({ model, price }: { model: string; price: object | null }) =>
      (held = { ...held, prices: price ? [{ model, ...price }] : [] }),
    "usage/setName": ({ model, countAs }: { model: string; countAs: string | null }) =>
      (held = { ...held, names: countAs ? [{ model, countAs }] : [] }),
  };
  let reads = 0;
  await mounted(<OwnPrices onChanged={() => reads++} />, async () => {
    await click(msg("project_actions.edit"));
    await type("localUsage.prices.model", "my-model");
    await type("localUsage.prices.input", "abc");
    await type("localUsage.prices.output", "15");
    assert.equal(button(msg("localUsage.prices.add"))!.disabled, true);
    assert.ok(text().includes(msg("localUsage.prices.invalid")));
    await type("localUsage.prices.input", "3");
    await click(msg("localUsage.prices.add"));
    assert.deepEqual(changes(), [
      { call: "usage/setPrice", args: [{ model: "my-model", price: PRICE }] },
    ]);
    assert.equal(reads, 1);

    await click("Edit my-model");
    await click(msg("localUsage.prices.kind.name"));
    await type("localUsage.prices.countAs", "big-model");
    await click(msg("project_actions.save"));
    // The new rule is safe before the old one goes away.
    assert.deepEqual(changes().slice(1), [
      { call: "usage/setName", args: [{ model: "my-model", countAs: "big-model" }] },
      { call: "usage/setPrice", args: [{ model: "my-model", price: null }] },
    ]);

    await click("Delete my-model");
    await click(msg("project_actions.delete"));
    assert.deepEqual(changes().at(-1), {
      call: "usage/setName",
      args: [{ model: "my-model", countAs: null }],
    });
    assert.deepEqual(held, { prices: [], names: [] });
    assert.equal(reads, 3);
  });
});

void test("a refused price keeps the form, and a failed read offers one more try", async () => {
  engine = { "usage/prices": () => ({ prices: [], names: [] }) };
  await mounted(<OwnPrices onChanged={() => assert.fail("nothing changed")} />, async () => {
    await click(msg("project_actions.edit"));
    await type("localUsage.prices.model", "my-model");
    await type("localUsage.prices.input", "3");
    await type("localUsage.prices.output", "15");
    await click(msg("localUsage.prices.add"));
    assert.ok([...document.querySelectorAll("input")].some((node) => node.value === "my-model"));
  });
  engine = {};
  await mounted(<OwnPrices onChanged={() => undefined} />, async () =>
    assert.ok(button(msg("settings.retry"))),
  );
});

void test("the engine off hides the own prices", async () => {
  state = "off";
  await mounted(<OwnPrices onChanged={() => undefined} />, async () => assert.equal(text(), ""));
  state = "on";
});

void test("the engine hears that this window is open, and again when it goes to the back", async () => {
  const seen: Array<Record<string, unknown>> = [];
  engine = {
    "keepAwake/lastFreeze": () => null,
    "keepAwake/seen": (now: Record<string, unknown>) => (seen.push(now), null),
  };
  await mounted(<LoadNotice />, async () => {
    await settle();
    assert.equal(seen.length, 1);
    assert.equal(seen[0]!.active, true);
    window.dispatchEvent(new window.Event("blur"));
    await settle();
    assert.equal(seen.length, 2);
    assert.equal(seen[1]!.window, seen[0]!.window);
  });
  window.dispatchEvent(new window.Event("blur"));
  await settle();
  assert.equal(seen.length, 2);
});

void test("the desktop app gives the power mode, and an old or late answer sends nothing", async () => {
  const seen: Array<Record<string, unknown>> = [];
  const answers: Array<(mode: boolean | null) => void> = [];
  engine = {
    "keepAwake/lastFreeze": () => null,
    "keepAwake/seen": (now: Record<string, unknown>) => (seen.push(now), null),
  };
  const before = window.skynetDesktop;
  window.skynetDesktop = {
    lowPower: () => new Promise<boolean | null>((resolve) => answers.push(resolve)),
  } as unknown as typeof window.skynetDesktop;
  const blur = () => window.dispatchEvent(new window.Event("blur"));
  try {
    await mounted(<LoadNotice />, async () => {
      blur();
      answers[1]!(true);
      await settle();
      answers[0]!(false);
      await settle();
      assert.deepEqual(seen.map(({ lowPower }) => lowPower), [true]);
      blur();
      answers[2]!(null);
      await settle();
      assert.equal(seen.length, 2);
      assert.ok(!("lowPower" in seen[1]!));
      blur();
    });
    answers[3]!(true);
    await settle();
    assert.equal(seen.length, 2);
  } finally {
    window.skynetDesktop = before;
  }
});

void test("a stop of the engine is told once, and an old one is not", async (t) => {
  const told: unknown[] = [];
  t.mock.method(toast, "warn", (words: unknown) => void told.push(words));
  const freeze = (at: number) => ({
    "keepAwake/lastFreeze": () => ({
      at: new Date(at).toISOString(),
      seconds: 12,
      load: null,
      cores: 8,
    }),
  });
  engine = freeze(Date.now() - 60_000);
  await mounted(<LoadNotice />, async () => assert.deepEqual(told, []));
  engine = freeze(Date.now() + 60_000);
  await mounted(<LoadNotice />, async () => {
    await settle();
    assert.equal(told.length, 1);
  });
});

void test("the delete of a rule keeps the text of another one", async () => {
  engine = {
    "usage/prices": () => ({ prices: [{ model: "old-model", ...PRICE }], names: [] }),
    "usage/setPrice": () => ({ prices: [], names: [] }),
  };
  await mounted(<OwnPrices onChanged={() => undefined} />, async () => {
    await click(msg("project_actions.edit"));
    await type("localUsage.prices.model", "new-model");
    await click("Delete old-model");
    await click(msg("project_actions.delete"));
    assert.equal(text().includes("old-model"), false);
    assert.ok([...document.querySelectorAll("input")].some((node) => node.value === "new-model"));
  });
});

const SOURCE = {
  id: "s1",
  name: "limits.example.test",
  label: null,
  kind: "http",
  url: "https://limits.example.test/quota",
  hasKey: true,
  enabled: true,
  checkedAt: "2026-03-02T10:00:00.000Z",
  error: null as string | null,
  unread: [] as string[],
  accounts: [] as unknown[],
};
const ACCOUNT = {
  id: "a1",
  name: "Team account",
  driver: "codex",
  plan: "Pro",
  limits: [
    { kind: "weekly", label: "Weekly", modelIds: null, usedPercent: 40, resetsAt: null },
    { kind: "other", label: "Extra", modelIds: null, usedPercent: null, resetsAt: null },
  ],
  unavailable: null,
  resetCredits: 2,
  nextCreditId: "c1",
  creditExpiresAt: null,
};
const sourceCalls = (method: string) =>
  calls.filter(({ call }) => call === `usageSources/${method}`).map(({ args }) => args);

void test("an address with limits is added with its key, and the key never comes back", async () => {
  let held: Array<typeof SOURCE> = [];
  engine = {
    "usageSources/list": () => held,
    "usageSources/save": () => (held = [{ ...SOURCE, accounts: [ACCOUNT] }]),
  };
  await mounted(<UsageSources />, async () => {
    assert.ok(text().includes(msg("localUsage.sources.empty")));
    await click(msg("localUsage.sources.add"));
    await type("settings.keys.field.endpoint", "ftp://limits.example.test");
    await click(msg("connectors.local_mcp.add_button"));
    assert.ok(text().includes(msg("text_generators.url_invalid")));
    assert.deepEqual(sourceCalls("save"), []);
    await type("settings.keys.field.endpoint", SOURCE.url);
    await type("settings.keys.field.key", "made-up-key");
    await click(msg("connectors.local_mcp.add_button"));
    assert.deepEqual(sourceCalls("save"), [
      [{ name: "", kind: "http", url: SOURCE.url, key: "made-up-key" }],
    ]);
    assert.ok(text().includes("Team account · Pro"));
    assert.ok(text().includes("40%"));
    assert.ok(text().includes(msg("localUsage.sources.unknownUse")));

    // A new address does not get the saved key, and the form says it.
    await click(`${msg("project_actions.edit")}: ${SOURCE.name}`);
    assert.ok(![...document.querySelectorAll("input")].some(({ value }) => value === "made-up-key"));
    assert.ok(!text().includes(msg("text_generators.key_new_address")));
    await type("settings.keys.field.endpoint", "https://other.example.test");
    assert.ok(text().includes(msg("text_generators.key_new_address")));
  });
});

void test("a hub needs its management key, and a refused address keeps the form", async () => {
  engine = { "usageSources/list": () => [] };
  await mounted(<UsageSources />, async () => {
    await click(msg("localUsage.sources.add"));
    await click(msg("localUsage.sources.kind.cliproxy"));
    await type("settings.keys.field.endpoint", "http://127.0.0.1:9");
    await click(msg("connectors.local_mcp.add_button"));
    assert.ok(text().includes(msg("text_generators.key_missing")));
    await type("localUsage.sources.managementKey", "made-up-key");
    await click(msg("connectors.local_mcp.add_button"));
    assert.equal(sourceCalls("save").length, 1);
    assert.ok(text().includes(msg("settings.upkeep.save_failed")));
  });
});

void test("a source is read again, reset after a question, turned off and removed", async () => {
  let held: Array<typeof SOURCE> = [{ ...SOURCE, error: "no answer", unread: ["gemini"], accounts: [ACCOUNT] }];
  engine = {
    "usageSources/list": () => held,
    "usageSources/refresh": () => (held = held.map((source) => ({ ...source, error: null }))),
    "usageSources/redeemReset": () => ({ outcome: "reset", warning: null }),
    "usageSources/setEnabled": (_id: string, enabled: boolean) =>
      (held = held.map((source) => ({ ...source, enabled, accounts: [] }))),
    "usageSources/remove": () => (held = []),
  };
  await mounted(<UsageSources />, async () => {
    assert.ok(text().includes(msg("localUsage.sources.failed")));
    assert.ok(text().includes(msg("localUsage.sources.unread", { names: "gemini" })));
    await click(msg("localUsage.sources.refresh"));
    assert.ok(!text().includes(msg("localUsage.sources.failed")));

    await click(`${msg("localUsage.reset.use")}: ${ACCOUNT.name}`);
    assert.deepEqual(sourceCalls("redeemReset"), []);
    await click(msg("localUsage.reset.use"));
    assert.deepEqual(sourceCalls("redeemReset"), [["s1", "a1", "c1"]]);
    assert.equal(sourceCalls("refresh").length, 2);

    await click(SOURCE.name);
    assert.deepEqual(sourceCalls("setEnabled"), [["s1", false]]);
    assert.ok(text().includes(msg("text_generators.off")));
    await click(`${msg("settings.keys.remove")}: ${SOURCE.name}`);
    await click(msg("settings.keys.remove"));
    assert.deepEqual(sourceCalls("remove"), [["s1"]]);
    assert.ok(text().includes(msg("localUsage.sources.empty")));
  });
});

void test("an old read says how long ago it was, not only a day and an hour", async () => {
  const checkedAt = new Date(Date.now() - 3 * 24 * 60 * 60 * 1000).toISOString();
  engine = { "usageSources/list": () => [{ ...SOURCE, checkedAt }] };
  await mounted(<UsageSources />, async () => {
    assert.ok(text().includes(msg("localUsage.sources.checked", { time: formatRelativeTime(checkedAt) })), text());
  });
});

void test("the engine off hides the sources", async () => {
  state = "off";
  await mounted(<UsageSources />, async () => assert.equal(text(), ""));
  state = "on";
});

void test("the public prices show their date, and a refresh reads the costs again only with new prices", async () => {
  let reads = 0;
  const pricing = { status: "fresh", fetched_at: "2026-03-10T12:00:00Z", known_models: 3 };
  await mounted(<PublicPrices pricing={pricing} onChanged={() => reads++} />, async () => {
    assert.match(text(), /Mar 10, 2026/);
    refreshed = { ...pricing, status: "cached" };
    await click(msg("localUsage.publicPrices.refresh"));
    assert.equal(reads, 0);
    assert.ok(text().includes(msg("localUsage.publicPrices.failed")));
    refreshed = null;
    await click(msg("localUsage.publicPrices.refresh"));
    assert.equal(reads, 0);
    refreshed = pricing;
    await click(msg("localUsage.publicPrices.refresh"));
    assert.equal(reads, 1);
    assert.ok(!text().includes(msg("localUsage.publicPrices.failed")));
  });
  await mounted(
    <PublicPrices pricing={{ ...pricing, status: "unavailable", fetched_at: null }} onChanged={() => reads++} />,
    async () => assert.ok(text().includes(msg("localUsage.publicPrices.none"))),
  );
});

void test("the usage page asks before the engine reads the history of an account", async () => {
  const requests = [
    { account: "codex", driver: "codex", folders: ["/home/me/.codex"] },
    { account: "claudeAgent-two", driver: "claudeAgent", folders: ["/home/me/two"] },
    { account: "other", driver: "other", folders: ["/home/me/other"] },
  ];
  let reads = 0;
  engine = {};
  await mounted(<UsageAccess requests={requests} onChanged={() => reads++} />, async () => {
    assert.ok(text().includes("/home/me/.codex"));
    assert.ok(text().includes("Claude Code (claudeAgent-two)"));
    assert.ok(!text().includes("/home/me/other"));
    await click(msg("localUsage.access.allow"));
    assert.ok(text().includes(msg("localUsage.access.failed")));
    assert.equal(reads, 0);

    engine = { "providers/setUsageAccess": () => null };
    await click(msg("localUsage.access.allow"));
    await click(msg("localUsage.access.deny"));
    assert.deepEqual(
      calls.slice(1).map(({ args }) => args),
      [
        ["claudeAgent-two", "allowed"],
        ["codex", "denied"],
      ],
    );
    assert.equal(reads, 2);
    assert.equal(text(), "");
  });
});

void test("the limits kept from Windows do not show while the engine runs in Linux", async () => {
  const report = (status: string) =>
    JSON.stringify({ clis: [{ cli: "codex", installed: true, accounts: [], quota: { status, windows: [] } }] });
  dom.window.localStorage.setItem("skynet.localCliUsage", report("ok"));
  dom.window.localStorage.setItem("skynet.localCliUsage.linux", report("reconnect"));
  let answer: (state: unknown) => void = () => {};
  const asked = new Promise((resolve) => (answer = resolve));
  Object.assign(dom.window, { skynetDesktop: { wslEngine: { state: () => asked } } });
  const Shown = () => <p>{useLastCliUsage()?.clis[0]?.quota.status ?? "nothing"}</p>;
  await mounted(<Shown />, async () => {
    assert.equal(text(), "nothing");
    answer({ running: "Ubuntu" });
    await settle();
    assert.equal(text(), "reconnect");
  });
});
