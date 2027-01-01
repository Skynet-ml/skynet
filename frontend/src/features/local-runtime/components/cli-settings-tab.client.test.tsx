/*
 * Mounts the CLI providers tab in jsdom on a fake backend.
 * cli-settings-tab.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { HostCliProvider } from "../lib/add-provider";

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
  DocumentFragment: dom.window.DocumentFragment,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  customElements: dom.window.customElements,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
dom.window.matchMedia = matchMedia;
Object.assign(globalThis, { matchMedia });
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");
dom.window.__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };
Object.assign(globalThis, { BroadcastChannel: undefined });

const { createRoot } = await import("react-dom/client");
const { SettingsModalProvider } = await import("@/features/settings");
const { PROVIDERS_CHANGED_EVENT } = await import("../lib/add-provider");
const { CliSettingsTab } = await import("./CliSettingsTab");
const { layoutHint, rememberLayout, resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { act } = React;

// jsdom has neither, and the open Select calls both.
dom.window.Element.prototype.scrollIntoView = () => {};
dom.window.Element.prototype.hasPointerCapture = () => false;

after(() => dom.window.close());

const provider = (id: string, name: string): HostCliProvider => ({
  id,
  name,
  label: null,
  kind: "cli",
  binary: id,
  installed: true,
  enabled: true,
  added: true,
  login_command: null,
  install_command: null,
  install_url: null,
  description: null,
  own_plan: true,
});

const backend = {
  providers: [provider("claude-code", "Claude"), provider("codex-cli", "Codex")],
  folders: { claude: "signed_in", codex: "signed_out", antigravity: "signed_out" } as Record<string, string>,
  /** What a CLI such as Kiro says about its sign-in. */
  ownSignIn: null as boolean | null,
  /** What the add of the user's own agent answers, and what it got. */
  own: null as { status: number; body: object } | null,
  ownSent: [] as unknown[],
  /** Holds back the folder reads. */
  gate: undefined as Promise<void> | undefined,
  /** Holds back the folder read of Antigravity. */
  antigravityGate: undefined as Promise<void> | undefined,
  /** Holds back the read of the CLI list. */
  listGate: undefined as Promise<void> | undefined,
  /** Holds back the read of a CLI's settings. */
  settingsGate: undefined as Promise<void> | undefined,
};

globalThis.fetch = async (input, init) => {
  const path = decodeURIComponent(String(input).replace("http://api.test", ""));
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  const [, cli, action] = /^\/local\/cli-usage\/(\w+)\/([\w-]+)$/.exec(path) ?? [];
  if (cli && action === "login-folder") {
    await backend.gate;
    if (cli === "antigravity") await backend.antigravityGate;
    return json({ status: backend.folders[cli] });
  }
  if (cli && action === "logout") {
    backend.folders[cli] = "signed_out";
    return json({ status: "signed_out" });
  }
  if (path.endsWith("/settings")) await backend.settingsGate;
  if (path.endsWith("/engine/status")) return json({ state: "off", message: null });
  if (path.endsWith("/settings")) return json({ program: null, found_program: null, env: [], fields: [] });
  if (path.endsWith("/local-agents")) {
    backend.ownSent.push(JSON.parse(String(init?.body)));
    return json(backend.own!.body, backend.own!.status);
  }
  if (path.includes("/registry")) return json({ agents: [] });
  if (path === "/local/host-cli/providers" || init?.method === "PUT") {
    await backend.listGate;
    return json({ providers: backend.providers });
  }
  if (path === "/local/host-cli/accounts") {
    const first = [{ id: "first", name: "", default: true, paused: false }];
    return json({ accounts: { "claude-code": first, "codex-cli": first, antigravity: first }, chat: {} });
  }
  if (path.endsWith("/login/status")) return json({ signed_in: backend.ownSignIn, ready: false });
  if (path.endsWith("/status")) {
    if (path.includes("antigravity")) return json({ signed_in: backend.ownSignIn, name: "" });
    const signedIn = backend.folders[path.includes("claude") ? "claude" : "codex"] === "signed_in";
    return json({ signed_in: signedIn, name: "" });
  }
  return json({ detail: "not here" }, 404);
};

const flush = () =>
  act(async () => {
    for (let i = 0; i < 30; i++) await new Promise((resolve) => setImmediate(resolve));
  });

let unmount = async () => {};
afterEach(() => unmount());

async function mount() {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  await act(async () =>
    root.render(
      <SettingsModalProvider>
        <CliSettingsTab />
      </SettingsModalProvider>,
    ),
  );
  await flush();
  const button = (name: RegExp, within: ParentNode = host) =>
    [...within.querySelectorAll("button")].find((b) => name.test(b.getAttribute("aria-label") ?? b.textContent ?? ""));
  return {
    host,
    button,
    picker: () => host.querySelector<HTMLElement>('[role="combobox"]')!,
    alert: () => host.querySelector("[role=alert]"),
    click: async (name: RegExp, within?: ParentNode) => {
      const found = button(name, within);
      assert.ok(found, `no ${name} button`);
      await act(async () => {
        found.focus();
        found.click();
      });
      await flush();
    },
    /** Open "Add an agent" from the picker. */
    add: async () => {
      await act(async () => {
        host
          .querySelector('[role="combobox"]')!
          .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      const item = [...document.querySelectorAll<HTMLElement>('[role="option"]')].at(-1)!;
      await act(async () => {
        item.focus();
        item.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      await flush();
      const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
      assert.ok(dialog, "the dialog is open");
      return dialog;
    },
  };
}

// This test runs first: the module keeps what it read of a CLI for the tests that follow.
void test("a CLI whose sign-in is not known shows no sign-in", async () => {
  const read = Promise.withResolvers<void>();
  backend.gate = read.promise;
  // The page must not wait for a CLI that cannot change which one shows first.
  const antigravity = Promise.withResolvers<void>();
  backend.antigravityGate = antigravity.promise;
  backend.folders.claude = "error";
  const closedList = Promise.withResolvers<void>();
  backend.listGate = closedList.promise;
  rememberLayout("cli-signed-out:claude-code", true);
  const closed = await mount();
  const terminalBone = (host: ParentNode) => host.querySelector('[class*="h-[calc(2.75rem+2px)]"]');
  assert.ok(terminalBone(closed.host), "the page of a signed-out CLI holds a terminal");
  await unmount();
  rememberLayout("cli-signed-out:claude-code", false);
  // Only the sign-in checks still run when the tab opens, as when another view started them.
  await act(async () => closedList.resolve());
  await flush();
  const list = Promise.withResolvers<void>();
  backend.listGate = list.promise;
  const tab = await mount();
  assert.ok(!terminalBone(tab.host), "the page of a signed-in CLI holds no terminal");
  assert.ok(!tab.picker(), "the list still loads");
  assert.match(tab.host.textContent ?? "", /Multiple accounts/, "the page that loads holds the place of the accounts");
  backend.listGate = undefined;
  await act(async () => list.resolve());
  await flush();
  assert.ok(!tab.host.querySelector("[data-cli]"), "a check that still runs shows no sign-in terminal");
  await act(() => new Promise((resolve) => setTimeout(resolve, 1100)));
  backend.gate = undefined;
  await act(async () => read.resolve());
  await flush();
  const learned = layoutHint("wait:cli-settings-page");
  assert.equal(learned, undefined, "reads that began before the tab opened teach no time");
  assert.ok(tab.alert(), "a failed check says so");
  assert.ok(!tab.host.querySelector("[data-cli]"), "a failed check offers no sign-in");
  backend.antigravityGate = undefined;
  await act(async () => antigravity.resolve());
  await flush();
  backend.folders.claude = "signed_in";
  await act(async () => tab.alert()!.querySelector("button")!.click());
  await flush();
  assert.ok(!tab.alert());
  assert.ok(!tab.host.querySelector("[data-cli]"), "a signed-in CLI offers no sign-in");
});

void test("a CLI with account rows signs out only in its account row", async () => {
  const tab = await mount();
  const signOuts = [...tab.host.querySelectorAll('[aria-label="Sign out"]')];
  assert.equal(signOuts.length, 1);
  assert.ok(signOuts[0]!.closest('[data-account="first"]'));
  assert.match(tab.picker().textContent ?? "", /Claude/);
  const account = () => tab.host.querySelector('[data-account="first"]')?.textContent ?? "";
  assert.match(account(), /Signed in/);
  await tab.click(/^Sign out$/);
  assert.match(account(), /Not signed in/);
});

void test("only an agent that the dialog added becomes the picked one", async () => {
  backend.folders = { claude: "signed_in", codex: "signed_in", antigravity: "signed_out" };
  const tab = await mount();
  let dialog = await tab.add();
  await tab.click(/^Cancel$/, dialog);
  backend.providers = [...backend.providers, provider("antigravity", "Antigravity")];
  await act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await flush();
  assert.match(tab.picker().textContent ?? "", /Claude/, "a cancelled dialog picks nothing");

  dialog = await tab.add();
  const codex = [...dialog.querySelectorAll<HTMLElement>('[role="radio"]')].find((r) => /Codex/.test(r.textContent ?? ""))!;
  await act(async () => codex.click());
  await tab.click(/^Next$/, dialog);
  await tab.click(/^(Add|Done|Save)/, dialog);
  assert.ok(!document.querySelector('[role="dialog"]'), "the dialog closed");
  assert.match(tab.picker().textContent ?? "", /Codex/, "the added agent was in the list before");
});

void test("a slow read of a CLI's settings shows its progress", async (t) => {
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  const { expectedWait } = await import("@/shared/lib/wait-estimate");
  const settings = Promise.withResolvers<void>();
  backend.settingsGate = settings.promise;
  const tab = await mount();
  const progress = () => tab.host.querySelectorAll('[role="progressbar"]').length;
  assert.equal(progress(), 0);
  const realNow = performance.now.bind(performance);
  t.mock.method(performance, "now", () => realNow() + 6000);
  await act(() => new Promise((resolve) => setTimeout(resolve, 600)));
  assert.equal(progress(), 1);
  backend.settingsGate = undefined;
  await act(async () => settings.resolve());
  await flush();
  assert.equal(progress(), 0);
  assert.ok((expectedWait("cli-settings") ?? 0) >= 6000);
});

void test("Antigravity shows no sign-in method, and signs out only in its account row", async () => {
  const { loadLoginFolders } = await import("@/features/local-usage");
  backend.providers = [provider("antigravity", "Antigravity")];
  const show = async (folder: string) => {
    backend.folders.antigravity = folder;
    backend.ownSignIn = folder === "signed_in";
    const tab = await mount();
    await act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
    await act(async () => void (await loadLoginFolders(true, ["antigravity"])));
    await flush();
    assert.match(tab.picker().textContent ?? "", /Antigravity/);
    return tab;
  };
  const signedIn = await show("signed_in");
  const signOuts = [...signedIn.host.querySelectorAll('[aria-label="Sign out"]')];
  assert.equal(signOuts.length, 1);
  assert.ok(signOuts[0]!.closest("[data-account]"));
  assert.equal(signedIn.host.querySelectorAll('[role="combobox"]').length, 1, "the picker, and no sign-in method");
  await unmount();
  const signedOut = await show("signed_out");
  assert.equal(signedOut.host.querySelectorAll('[role="combobox"]').length, 1, "no panel above the account");
  assert.ok(!signedOut.host.querySelector("[data-cli]"));
  assert.ok(signedOut.host.querySelector("[data-account]"));
});

void test("a CLI shows its sign-in only in its account row", async () => {
  backend.providers = [provider("kiro", "Kiro")];
  backend.ownSignIn = true;
  const tab = await mount();
  await act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await flush();
  assert.match(tab.picker().textContent ?? "", /Kiro/);
  const account = tab.host.querySelector("[data-account]");
  assert.ok(account, "the CLI has an account row");
  assert.match(account.textContent ?? "", /Signed in/);
  account.remove();
  assert.doesNotMatch(tab.host.textContent ?? "", /Signed in|Ready/);
});

void test("the user adds an agent by its command, with one argument on each line", async () => {
  backend.providers = [provider("claude-code", "Claude")];
  const tab = await mount();
  await act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await flush();
  const type = async (field: string, value: string) => {
    const input = tab.host.querySelector<HTMLInputElement>(`form [id$="-${field}"]`)!;
    const proto = field === "args" ? dom.window.HTMLTextAreaElement : dom.window.HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  };
  const submit = async () => {
    await act(async () => tab.host.querySelector<HTMLButtonElement>('form [type="submit"]')!.click());
    await flush();
  };
  await tab.click(/your own ACP command|own\.title/);
  await type("name", " My agent ");
  await type("command", "/opt/my agent");
  await type("args", "--say\nhello; $(world)\n\n");
  backend.own = { status: 422, body: { detail: { code: "local_command" } } };
  await submit();
  assert.match(tab.alert()?.textContent ?? "", /find or run this command|own\.error\.command/);

  const mine = { ...provider("acp:local-my-agent", "My agent"), kind: "acp" } as HostCliProvider;
  backend.providers = [...backend.providers, mine];
  backend.own = { status: 200, body: { id: mine.id, providers: backend.providers } };
  await submit();
  const sent = { name: "My agent", command: "/opt/my agent", args: ["--say", "hello; $(world)"] };
  assert.deepEqual(backend.ownSent, [sent, sent]);
  assert.equal(tab.alert(), null);
  assert.match(tab.picker().textContent ?? "", /My agent/);
});

void test("the end of a removal keeps the CLI that the user picked meanwhile", async () => {
  const added = { ...provider("acp:added", "Added agent"), kind: "acp" } as HostCliProvider;
  backend.providers = [provider("claude-code", "Claude"), provider("codex-cli", "Codex"), added];
  const tab = await mount();
  await act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await flush();
  const pick = async (name: RegExp) => {
    await act(async () => {
      tab.picker().dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    const item = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find((o) => name.test(o.textContent ?? ""))!;
    await act(async () => {
      item.focus();
      item.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    await flush();
  };
  await pick(/Added agent/);
  const removal = Promise.withResolvers<void>();
  const answer = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    if (init?.method !== "DELETE" && init?.method !== "PUT") return answer(input, init);
    await removal.promise;
    backend.providers = backend.providers.filter(({ id }) => id !== added.id);
    return new Response(JSON.stringify({ providers: backend.providers }));
  };
  try {
    await tab.click(/^(Remove|Delete) Added agent$/);
    await pick(/Codex/);
    assert.match(tab.picker().textContent ?? "", /Codex/);
    await act(async () => removal.resolve());
    await flush();
    assert.match(tab.picker().textContent ?? "", /Codex/);
  } finally {
    globalThis.fetch = answer;
  }
});
