/*
 * Mounts the Git services of the settings on a fake engine in jsdom. connectors-tab.render.test.ts runs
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
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { SourceControlSection } = await import("./SourceControlSection");

// Radix scrolls to the chosen item; jsdom cannot scroll.
dom.window.Element.prototype.scrollIntoView = () => {};
after(() => dom.window.close());

const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 30)));
const labelled = (name: string) => document.querySelector<HTMLElement>(`[aria-label="${name}"]`);
const page = () => document.body.textContent ?? "";
const rows = () => [...document.querySelectorAll("li")].map((el) => el.textContent ?? "");
async function choose(name: string, label = msg("source_control.merge_method")) {
  const menu = labelled(label);
  assert.ok(menu);
  React.act(
    () =>
      void menu.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      ),
  );
  await settle();
  const option = [...document.querySelectorAll("[role=option]")].find(
    (el) => el.textContent === name,
  );
  assert.ok(option, `the choice "${name}" shows`);
  React.act(
    () =>
      void option.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      ),
  );
  await settle();
}

let calls: Array<[string, ...unknown[]]> = [];
const of = (name: string) =>
  calls.filter(([each]) => each === `sourceControl/${name}`).map(([, ...args]) => args);
let unmount = () => {};
afterEach(() => unmount());

/** Shows the section. An error refuses the call. */
async function mount(answers: Record<string, (...args: never[]) => unknown>, local = true) {
  calls = [];
  localStorage.clear();
  resetLayoutHintsForTests();
  Object.assign(dom.window, { __APP_ENV__: { localMode: local } });
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/local/engine/status"))
      return Response.json({ state: "ready", message: null });
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({});
    const { args } = JSON.parse(String(init?.body)) as { args: never[] };
    calls.push([name, ...args]);
    const value = answers[name.replace("sourceControl/", "")]?.(...args);
    return value instanceof Error
      ? Response.json({ code: "refused", message: value.message }, { status: 409 })
      : Response.json({ result: value ?? null });
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <SourceControlSection />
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

const host = (kind: string, more: object) => ({
  kind,
  label: kind,
  available: true,
  version: null,
  signedIn: null,
  accounts: [],
  offered: true,
  choices: [],
  ...more,
});
const accountsOf = (more: object) => ({
  host: "github.com",
  on: true,
  account: null,
  accounts: ["ada"],
  broken: [],
  variable: null,
  rules: null,
  newRules: [],
  ...more,
});
const ADA = { host: "github.com", account: "ada", active: true };
const FOUND = {
  tools: [{ kind: "git", label: "Git", available: true, version: "2.50" }],
  hosts: [
    host("github", { signedIn: true, accounts: [ADA] }),
    host("gitlab", { available: false }),
    host("bitbucket", { signedIn: false }),
    host("azure-devops", {}),
  ],
};

void test("the web app has no such section and asks nothing", async () => {
  await mount({ discover: () => FOUND }, false);
  assert.equal(document.querySelector("[data-setup=source-control]"), null);
  assert.deepEqual(calls, []);
});

void test("each service says what is installed and who is signed in, and a new check reads again", async () => {
  let found = FOUND;
  await mount({ discover: () => found, mergeMethod: () => ({ general: null, own: null }) });
  assert.deepEqual(rows(), [
    `Git${formatMsg("source_control.installed", { version: "2.50" })}`,
    `github${formatMsg("source_control.signed_in_as", { accounts: "ada (github.com)" })}`,
    `gitlab${msg("source_control.not_installed")}`,
    `bitbucket${msg("source_control.not_signed_in")}`,
    `azure-devops${msg("source_control.unknown")}`,
  ]);
  found = { ...FOUND, hosts: [host("gitlab", { signedIn: true })] };
  const before = of("discover").length;
  React.act(() => labelled(msg("source_control.check"))?.click());
  await settle();
  assert.equal(of("discover").length, before + 1);
  assert.deepEqual(rows().slice(1), [`gitlab${msg("source_control.signed_in")}`]);
});

void test("a failed check says so without the raw reason, and can run again", async () => {
  let works = false;
  await mount({
    discover: () => (works ? FOUND : new Error("raw reason")),
    mergeMethod: () => ({ general: null, own: null }),
  });
  assert.ok(page().includes(msg("source_control.load_failed")));
  assert.ok(!page().includes("raw reason"));
  works = true;
  React.act(() => labelled(msg("source_control.check"))?.click());
  await settle();
  assert.equal(rows().length, 5);
  assert.ok(!page().includes(msg("source_control.load_failed")));
});

void test("the default merge method saves, goes back to the first one, and a refused change returns", async () => {
  let general: string | null = "squash";
  let refuse = false;
  await mount({
    discover: () => FOUND,
    mergeMethod: () => ({ general, own: null }),
    setMergeMethod: ({ method }: { method: string | null }) => {
      if (refuse) return new Error("raw reason");
      general = method;
    },
  });
  const shown = () => labelled(msg("source_control.merge_method"))?.textContent ?? "";
  assert.ok(shown().includes(msg("pull_requests.merge_squash")));
  await choose(msg("pull_requests.merge_rebase"));
  await choose(msg("source_control.merge_first"));
  assert.deepEqual(of("setMergeMethod"), [[{ method: "rebase" }], [{ method: null }]]);
  refuse = true;
  await choose(msg("pull_requests.merge_merge"));
  assert.ok(shown().includes(msg("source_control.merge_first")));
  assert.ok(page().includes(msg("settings.upkeep.save_failed")));
  assert.ok(!page().includes("raw reason"));
});

void test("a service can be off for new repositories, and a refused change goes back", async () => {
  let offered = true;
  let refuse = false;
  await mount({
    discover: () => ({ tools: [], hosts: [host("github", { offered })] }),
    mergeMethod: () => ({ general: null, own: null }),
    setOffered: ({ on }: { on: boolean }) => {
      if (refuse) return new Error("raw reason");
      offered = on;
    },
  });
  const name = formatMsg("source_control.offer", { service: "github" });
  const flip = async () => {
    React.act(() => labelled(name)?.click());
    await settle();
  };
  assert.equal(labelled(name)?.getAttribute("aria-checked"), "true");
  await flip();
  assert.deepEqual(of("setOffered"), [[{ kind: "github", on: false }]]);
  assert.equal(labelled(name)?.getAttribute("aria-checked"), "false");
  refuse = true;
  await flip();
  assert.equal(labelled(name)?.getAttribute("aria-checked"), "false");
  assert.ok(page().includes(msg("settings.upkeep.save_failed")));
  assert.ok(!page().includes("raw reason"));
});

void test("only a host with two accounts asks which one to use", async () => {
  let account: string | null = null;
  await mount({
    discover: () => ({
      tools: [],
      hosts: [
        host("github", { choices: [accountsOf({ account, accounts: ["ada", "auto"] })] }),
        host("gitlab", {}),
      ],
    }),
    mergeMethod: () => ({ general: null, own: null }),
    setAccount: (input: { account: string | null }) => void (account = input.account),
  });
  const name = formatMsg("source_control.account", { host: "github.com" });
  assert.equal(labelled(formatMsg("source_control.account", { host: "gitlab.com" })), null);
  assert.ok(labelled(name)?.textContent?.includes(msg("source_control.account_active")));
  await choose("auto", name);
  assert.ok(labelled(name)?.textContent?.includes("auto"));
  await choose(msg("source_control.account_active"), name);
  assert.deepEqual(of("setAccount"), [
    [{ kind: "github", host: "github.com", account: "auto" }],
    [{ kind: "github", host: "github.com", account: null }],
  ]);
});

void test("a host with one account asks nothing about accounts, and can be off", async () => {
  let on = true;
  let refuse = false;
  await mount({
    discover: () => ({ tools: [], hosts: [host("github", { choices: [accountsOf({ on })] })] }),
    mergeMethod: () => ({ general: null, own: null }),
    setHostOn: (input: { on: boolean }) => {
      if (refuse) return new Error("raw reason");
      on = input.on;
    },
  });
  const toggle = () =>
    [...document.querySelectorAll<HTMLElement>("[role=switch][aria-labelledby]")].find(
      (el) =>
        document.getElementById(el.getAttribute("aria-labelledby")!)?.textContent ===
        formatMsg("source_control.use_host", { host: "github.com" }),
    );
  const flip = async () => {
    React.act(() => toggle()?.click());
    await settle();
  };
  assert.equal(labelled(formatMsg("source_control.account", { host: "github.com" })), null);
  await flip();
  assert.deepEqual(of("setHostOn"), [[{ kind: "github", host: "github.com", on: false }]]);
  assert.equal(toggle()?.getAttribute("aria-checked"), "false");
  refuse = true;
  await flip();
  assert.equal(toggle()?.getAttribute("aria-checked"), "false");
  assert.ok(page().includes(msg("settings.upkeep.save_failed")));
  assert.ok(!page().includes("raw reason"));
});

void test("the page names a signed-out choice, a broken account and a variable that replaces the choice", async () => {
  await mount({
    discover: () => ({
      tools: [],
      hosts: [
        host("github", {
          choices: [accountsOf({ account: "gone", broken: ["old"], variable: "GH_TOKEN" })],
        }),
      ],
    }),
    mergeMethod: () => ({ general: null, own: null }),
  });
  const name = formatMsg("source_control.account", { host: "github.com" });
  assert.ok(labelled(name)?.textContent?.includes("gone"));
  assert.ok(page().includes(msg("source_control.account_gone")));
  assert.ok(page().includes(formatMsg("source_control.account_broken", { account: "old" })));
  assert.ok(
    page().includes(formatMsg("source_control.account_variable", { variable: "GH_TOKEN" })),
  );
});

void test("an owner gets its own account, and the rule can change and go away", async () => {
  const start = { kind: "owner", name: "acme", account: "work" };
  let rules: Array<typeof start> = [];
  await mount({
    discover: () => ({
      tools: [],
      hosts: [
        host("github", {
          choices: [
            accountsOf({ accounts: ["ada", "work"], rules, newRules: rules.length ? [] : [start] }),
          ],
        }),
      ],
    }),
    mergeMethod: () => ({ general: null, own: null }),
    setAccount: ({ account }: { account: string | null }) =>
      void (rules = account === null ? [] : [{ ...start, account }]),
  });
  const add = () =>
    [...document.querySelectorAll("button")].find(
      (el) => el.textContent === msg("source_control.rule_add"),
    );
  assert.ok(page().includes(msg("source_control.rules_none")));
  React.act(
    () =>
      void add()?.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      ),
  );
  await settle();
  const item = [...document.querySelectorAll<HTMLElement>("[role=menuitem]")];
  assert.deepEqual(
    item.map((el) => el.textContent),
    ["acme"],
  );
  React.act(() => item[0]!.click());
  await settle();
  assert.ok(labelled("acme")?.textContent?.includes("work"));
  assert.equal(add()?.disabled, true);
  await choose("ada", "acme");
  assert.ok(labelled("acme")?.textContent?.includes("ada"));
  React.act(() => labelled(formatMsg("source_control.rule_remove", { name: "acme" }))?.click());
  await settle();
  assert.equal(labelled("acme"), null);
  const rule = { kind: "owner", name: "acme" };
  assert.deepEqual(
    of("setAccount").map(([input]) => input),
    ["work", "ada", null].map((account) => ({
      kind: "github",
      host: "github.com",
      account,
      rule,
    })),
  );
});
