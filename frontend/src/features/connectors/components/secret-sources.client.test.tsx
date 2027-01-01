/*
 * Mounts the secret sources of the settings on a fake engine in jsdom. connectors-tab.render.test.ts runs
 * this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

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
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // next-auth's channel keeps the process alive after the last test.
  BroadcastChannel: undefined,
  // The tooltip measures its trigger; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
Object.assign(dom.window, {
  __APP_ENV__: { localMode: true },
  __APP_MESSAGES__: buildActiveCatalog("en"),
});

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { ToastContainer } = await import("react-toastify");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { SecretSourcesSection } = await import("./SecretSourcesSection");

after(() => dom.window.close());

const settle = (ms = 30) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const page = () => document.body.textContent ?? "";
const named = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button, a, [role=radio]")].find(
    (el) => (el.getAttribute("aria-label") ?? el.textContent ?? "").trim() === name,
  );
async function click(name: string) {
  const el = named(name);
  assert.ok(el, `"${name}" shows`);
  React.act(() => el.click());
  await settle();
}
const field = (name: string) => {
  const label = [...document.querySelectorAll("label")].find((el) => el.textContent === name);
  return (label ? document.getElementById(label.htmlFor) : document.querySelector(`[aria-label="${name}"]`)) as HTMLInputElement | null;
};
async function write(name: string, value: string) {
  const el = field(name);
  assert.ok(el, `the field "${name}" shows`);
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle(5);
}

/** The engine's refusal of one call. */
class Refusal {
  readonly code: string;
  readonly reason?: string;
  constructor(code: string, reason?: string) {
    this.code = code;
    this.reason = reason;
  }
}
let calls: Array<[string, ...unknown[]]> = [];
const of = (name: string) => calls.filter(([each]) => each === name).map(([, ...args]) => args);
let unmount = () => {};
afterEach(() => unmount());

/** Shows the part on a fake engine. Give the answers by `group/method`. */
async function mount(node: React.ReactNode, answers: Record<string, (...args: never[]) => unknown>, local = true) {
  calls = [];
  localStorage.clear();
  Object.assign(dom.window, { __APP_ENV__: { localMode: local } });
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/local/engine/status")) return Response.json({ state: "ready", message: null });
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({});
    const { args } = JSON.parse(String(init?.body)) as { args: never[] };
    calls.push([name, ...args]);
    const value = await answers[name]?.(...args);
    return value instanceof Refusal
      ? Response.json({ code: value.code, message: "raw engine text", reason: value.reason }, { status: 409 })
      : Response.json({ result: value ?? null });
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        {node}
        <ToastContainer />
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
    unmount = () => {};
  };
  await settle();
}

const WORK = {
  id: "s1",
  name: "Work",
  account: "team.1password.test",
  uses: [{ area: "git", owner: "GitHub", field: "github.com" }],
};
const list = (more: object = {}) => ({
  sources: [WORK],
  environmentFile: "/data/service.env",
  signIn: "service-account",
  ...more,
});

void test("the web app has no secret sources and asks nothing", async () => {
  await mount(<SecretSourcesSection />, { "secretSources/list": () => list() }, false);
  assert.equal(document.querySelector("[data-setup=secret-sources]"), null);
  assert.deepEqual(calls, []);
});

void test("the first source is added, and a refused one says why without the raw text", async () => {
  let sources: unknown[] = [];
  let refuse: string | undefined = "taken";
  await mount(<SecretSourcesSection />, {
    "secretSources/list": () => list({ sources }),
    "secretSources/save": () => {
      if (refuse) return new Refusal("invalid", refuse);
      sources = [WORK];
      return null;
    },
  });
  assert.ok(page().includes(msg("secret_sources.empty")));
  await click(msg("secret_sources.add"));
  await write(msg("secret_sources.name"), " Work ");
  await write(msg("secret_sources.account"), "team.1password.test");
  await click(msg("connectors.local_mcp.add_button"));
  assert.ok(page().includes(msg("secret_sources.wrong_taken")), page());
  assert.doesNotMatch(page(), /raw engine text/);
  refuse = undefined;
  await click(msg("connectors.local_mcp.add_button"));
  assert.deepEqual(of("secretSources/save").at(-1), [{ name: "Work", account: "team.1password.test" }]);
  assert.equal(document.querySelector("[role=dialog]"), null);
  assert.ok(page().includes(formatMsg("secret_sources.used", { count: 1 })), page());
});

void test("a test reads a place one time, and an answer for an older place does not show", async () => {
  let answer: (value: unknown) => void = () => {};
  await mount(<SecretSourcesSection />, {
    "secretSources/list": () => list(),
    "secretSources/check": () => new Promise((done) => (answer = done)),
  });
  await click(formatMsg("secret_sources.test_name", { name: "Work" }));
  const place = msg("secret_sources.reference");
  await write(place, "op:/bad");
  assert.equal((named(msg("secret_sources.test")) as HTMLButtonElement).disabled, true);
  await write(place, "op://vault/one/field");
  await click(msg("secret_sources.test"));
  assert.deepEqual(of("secretSources/check"), [[{ provider: "s1", reference: "op://vault/one/field" }]]);
  await write(place, "op://vault/two/field");
  answer({ problem: null });
  await settle();
  assert.ok(!page().includes(msg("secret_sources.test_works")), page());
  await click(msg("secret_sources.test"));
  answer({ problem: "No item has this name." });
  await settle();
  assert.equal(document.querySelector("[role=alert]")?.textContent, "No item has this name.");
});

void test("a removal names the settings that lose their secret, and waits for the answer", async () => {
  let sources: unknown[] = [WORK];
  await mount(<SecretSourcesSection />, {
    "secretSources/list": () => list({ sources }),
    "secretSources/remove": () => void (sources = []),
  });
  await click(formatMsg("secret_sources.remove_name", { name: "Work" }));
  assert.ok(page().includes(msg("secret_sources.remove_used")));
  assert.ok(page().includes(`${msg("secret_sources.area_git")}: GitHub · github.com`), page());
  assert.deepEqual(of("secretSources/remove"), []);
  await click(msg("secret_sources.remove"));
  assert.deepEqual(of("secretSources/remove"), [["s1"]]);
  assert.ok(page().includes(msg("secret_sources.empty")), page());
});

void test("the sign-in state says what is set, how to set it, and that agents can read the file", async () => {
  await mount(<SecretSourcesSection />, { "secretSources/list": () => list({ signIn: null }) });
  assert.ok(page().includes(msg("secret_sources.sign_in_none")));
  assert.ok(page().includes("/data/service.env"));
  assert.ok(page().includes(msg("secret_sources.agents_can_read")));
  unmount();
  await mount(<SecretSourcesSection />, { "secretSources/list": () => list() });
  assert.ok(page().includes(msg("secret_sources.sign_in_account")));
  assert.ok(!page().includes(msg("secret_sources.sign_in_steps")));
  assert.ok(page().includes(msg("secret_sources.agents_can_read")));
});

void test("a list that cannot be read says so and can be read again", async () => {
  let fail = true;
  await mount(<SecretSourcesSection />, {
    "secretSources/list": () => (fail ? new Refusal("refused") : list()),
  });
  assert.ok(page().includes(msg("secret_sources.load_failed")));
  fail = false;
  await click(msg("settings.retry"));
  assert.ok(page().includes("team.1password.test"), page());
});
