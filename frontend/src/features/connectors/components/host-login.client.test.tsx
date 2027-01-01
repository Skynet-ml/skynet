/*
 * Mounts the sign-in of a Git service on a fake engine in jsdom. connectors-tab.render.test.ts runs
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
const { HostLoginDialog } = await import("./HostLoginDialog");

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

const service = (kind: string, label: string) =>
  ({ kind, label, available: true, version: null, signedIn: null, accounts: [], offered: true, choices: [] }) as never;
const GITHUB = service("github", "GitHub");
const PER_HOST = {
  defaultHost: "github.com",
  variable: "GH_TOKEN",
  program: "gh",
  newTokenUrl: "https://{host}/settings/tokens",
};
const token = (key: string, more: object = {}) => ({ key, secret: true, saved: true, text: null, reference: null, ...more });
let saves = 0;
const show = (login: object, answers: Parameters<typeof mount>[1] = {}, host = GITHUB) => {
  saves = 0;
  return mount(
    <HostLoginDialog host={host} login={login as never} onClose={() => {}} onSaved={async () => void saves++} />,
    answers,
  );
};
const tokenField = () => msg("host_login.field_token");

void test("a token goes to the engine for its own host, and leaves the page", async () => {
  await show({ fields: [], perHost: PER_HOST, app: null });
  assert.equal(named(msg("host_login.app_sign_in")), undefined, "no app is registered");
  await write(msg("host_login.host"), "https://Git.Example.test/login");
  assert.equal((named(msg("host_login.new_token")) as HTMLAnchorElement).href, "https://git.example.test/settings/tokens");
  await write(tokenField(), " made-up-token ");
  assert.equal(field(tokenField())?.type, "password");
  await click(formatMsg("host_login.save", { name: tokenField() }));
  assert.deepEqual(of("sourceControl/saveLogin"), [[{ kind: "github", field: "git.example.test", value: "made-up-token" }]]);
  assert.equal(saves, 1);
  assert.equal(field(tokenField())?.value, "");
  assert.equal(document.body.innerHTML.includes("made-up-token"), false);
});

void test("a refused token stays in its field and the raw text does not show", async () => {
  await show({ fields: [], perHost: PER_HOST, app: null }, { "sourceControl/saveLogin": () => new Refusal("invalid") });
  await write(tokenField(), "made-up-token");
  await click(formatMsg("host_login.save", { name: tokenField() }));
  assert.ok(page().includes(msg("host_login.invalid")), page());
  assert.doesNotMatch(page(), /raw engine text/);
  assert.equal(field(tokenField())?.value, "made-up-token");
  assert.equal(saves, 0);
});

void test("a saved token can go away, and a token can stay in a secret source", async () => {
  await show(
    { fields: [token("github.com")], perHost: PER_HOST, app: null },
    { "secretSources/list": () => ({ sources: [{ id: "s1", name: "Work", account: "a.test", uses: [] }] }) },
  );
  await click(formatMsg("host_login.remove", { name: "github.com" }));
  assert.deepEqual(of("sourceControl/saveLogin"), [[{ kind: "github", field: "github.com", value: null }]]);
  await click(msg("secret_sources.from_source"));
  await write(msg("secret_sources.reference"), "op://vault/git/token");
  await click(formatMsg("host_login.save", { name: tokenField() }));
  assert.deepEqual(of("sourceControl/saveLogin").at(-1), [
    { kind: "github", field: "github.com", value: { provider: "s1", reference: "op://vault/git/token" } },
  ]);
});

void test("a service with fixed fields shows its text and not its token", async () => {
  await show(
    { fields: [token("email", { secret: false, text: "me@example.test" }), token("apiToken")], perHost: null, app: null },
    {},
    service("bitbucket", "Bitbucket"),
  );
  assert.equal(field(msg("host_login.field_email"))?.value, "me@example.test");
  assert.equal(field(msg("host_login.field_api_token"))?.value, "");
  assert.equal(field(msg("host_login.field_api_token"))?.placeholder, msg("host_login.saved"));
});

const APP = { fields: [], perHost: PER_HOST, app: { host: "github.com", signedIn: false } };
const CODE = { code: "ABCD-1234", url: "https://github.com/login/device", expiresAt: Date.now() + 900_000 };

void test("the app sign-in starts only on a click, shows the code and ends when the service agrees", async () => {
  let state: object = { status: "waiting" };
  await show(APP, { "sourceControl/startAppSignIn": () => CODE, "sourceControl/appSignInState": () => state });
  assert.deepEqual(of("sourceControl/startAppSignIn"), []);
  await click(msg("host_login.app_sign_in"));
  assert.ok(page().includes("ABCD-1234"));
  assert.equal((named(msg("host_login.app_open")) as HTMLAnchorElement).href, CODE.url);
  state = { status: "done" };
  await settle(2_100);
  assert.equal(saves, 1);
  assert.ok(!page().includes("ABCD-1234"), page());
  assert.deepEqual(of("sourceControl/cancelAppSignIn"), []);
});

void test("a refused app sign-in says so, and a closed dialog cancels the wait", async () => {
  await show(APP, {
    "sourceControl/startAppSignIn": () => CODE,
    "sourceControl/appSignInState": () => ({ status: "failed", reason: "denied" }),
  });
  await click(msg("host_login.app_sign_in"));
  await settle(2_100);
  assert.ok(page().includes(msg("host_login.app_denied")), page());
  assert.equal(saves, 0);
  await click(msg("host_login.app_sign_in"));
  unmount();
  await settle();
  assert.deepEqual(of("sourceControl/cancelAppSignIn"), [[{ kind: "github", host: "github.com" }]]);
});

void test("a signed-in app says that a saved token wins, and signs out", async () => {
  await show({ fields: [token("github.com")], perHost: PER_HOST, app: { host: "github.com", signedIn: true } });
  assert.ok(page().includes(msg("host_login.app_token_wins")));
  await click(msg("host_login.app_sign_out"));
  assert.deepEqual(of("sourceControl/appSignOut"), [[{ kind: "github", host: "github.com" }]]);
  assert.equal(saves, 1);
});
