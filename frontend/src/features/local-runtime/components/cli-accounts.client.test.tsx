/*
 * Mounts the CLI accounts section in jsdom. cli-accounts.render.test.ts spawns it
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { HostCliProvider } from "../lib/add-provider";
import type { CliAccount } from "../lib/cli-accounts";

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

const { createRoot } = await import("react-dom/client");
const { CliAccountsSection } = await import("./CliAccounts");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { act } = React;

after(() => dom.window.close());
afterEach(() => {
  dom.window.sessionStorage.clear();
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  engineRows = null;
  colors = [];
  colorFails = false;
  engineCalls = [];
  engineAnswers = {};
});

const cli = (id: string, name: string, installed = true): HostCliProvider => ({
  id,
  name,
  label: null,
  kind: "cli",
  binary: id,
  installed,
  enabled: true,
  added: false,
  login_command: `${id} login`,
  install_command: null,
  install_url: null,
  description: null,
  own_plan: true,
});

interface Sent {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

/** Holds back the sign-in states while a test looks at the row. */
let gate: Promise<void> | undefined;
/** Why a sign-in does not start; `null` lets it start, and it ends as done at once. */
let loginRefusal: string | null = "start_failed";
/** Whether the provider list answers with an error. */
let providersFail = false;
/** The emails that a sign-in check gives, by account; the others keep the name of their row. */
let emails: Record<string, string> = {};

/** The engine's rows; null while the engine is off. */
let engineRows: Array<Record<string, unknown>> | null = null;
/** The colors that the engine got. */
let colors: unknown[][] = [];
/** The other calls to the engine's accounts, and their answers. */
let engineCalls: Array<[string, unknown[]]> = [];
let engineAnswers: Record<string, unknown> = {};
/** Whether the engine refuses a color. */
let colorFails = false;

/** What a CLI with one account answers about its sign-in. */
let own: { signed_in: boolean | null; ready: boolean; sign_out?: boolean } = { signed_in: null, ready: false };

/** Mount the section on a fake backend; `refuse` is the reason the next change gets. */
async function mount(
  rows: CliAccount[],
  signedIn: Record<string, boolean | null> = {},
  refuse?: string,
  providerId = "claude-code",
) {
  let accounts = rows;
  const sent: Sent[] = [];
  const checks: string[] = [];
  const logins: string[] = [];
  globalThis.fetch = async (input, init) => {
    const path = decodeURIComponent(String(input).replace("http://api.test", ""));
    const method = init?.method ?? "GET";
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (path === "/local/host-cli/providers") {
      if (providersFail) return json({}, 500);
      return json({ providers: [cli(providerId, "Claude"), cli("codex-cli", "Codex", false)] });
    }
    if (path.endsWith("/login/status")) return json(own);
    if (path === `/local/host-cli/providers/${providerId}/logout`) {
      sent.push({ method, path, body: null });
      own = { signed_in: false, ready: false, sign_out: own.sign_out };
      return json({ signed_in: false });
    }
    if (path === "/local/engine/status") return json({ state: engineRows ? "ready" : "off", message: null });
    if (path.endsWith("/providers/list")) return json({ result: engineRows });
    if (path.endsWith("/providers/setColor")) {
      const { args } = JSON.parse(String(init!.body)) as { args: unknown[] };
      colors.push(args);
      if (colorFails) return json({ code: "internal", message: "raw text", reason: null }, 500);
      engineRows = engineRows!.map((row) => (row.account === args[0] ? { ...row, color: args[1] ?? null } : row));
      return json({ result: null });
    }
    if (path.startsWith("/local/engine/") && path.includes("/providers/")) {
      const name = path.split("/").at(-1)!;
      engineCalls.push([name, (JSON.parse(String(init?.body ?? "{}")) as { args?: unknown[] }).args ?? []]);
      return name in engineAnswers
        ? json({ result: engineAnswers[name] })
        : json({ code: "refused", message: "raw text", reason: null }, 409);
    }
    if (path.endsWith("/status")) {
      await gate;
      const id = path.split("/").at(-2)!;
      checks.push(id);
      // The check saves the email with the account, so the next list has it too.
      accounts = accounts.map((row) => (row.id === id ? { ...row, name: emails[id] ?? row.name } : row));
      const account = accounts.find((row) => row.id === id);
      if (!account) return json({ detail: "not here" }, 404);
      return json({ signed_in: signedIn[id] ?? null, name: account.name });
    }
    if (path.endsWith("/login")) {
      logins.push(path.split("/").at(-2)!);
      if (loginRefusal) return json({ detail: loginRefusal }, 409);
      return json({
        provider: logins.at(-1),
        kind: "login",
        status: "done",
        method: null,
        url: null,
        user_code: null,
        exit_code: 0,
        error: null,
      });
    }
    if (!path.startsWith("/local/host-cli/accounts")) return json({ detail: "not here" }, 404);
    if (method !== "GET") {
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
      sent.push({ method, path, body });
      if (refuse) return json({ detail: refuse }, 409);
      if (path.endsWith("/logout")) {
        signedIn[path.split("/").at(-2)!] = false;
        return json({ status: "signed_out" });
      }
      if (method === "PUT") {
        const order = body!.accounts as string[];
        accounts = order.map((id) => accounts.find((row) => row.id === id)!);
      }
      if (method === "POST") {
        const account = { id: "new", name: "", default: false, paused: false };
        accounts = [...accounts, account];
        return json({ account });
      }
    }
    return json({
      accounts: { [providerId]: accounts, "codex-cli": [first] },
      chat: {},
    });
  };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const flush = () =>
    act(async () => {
      for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
    });
  await act(async () => root.render(<CliAccountsSection providerId={providerId} />));
  await flush();
  const find = (selector: string, name: string) =>
    [...document.querySelectorAll<HTMLElement>(selector)].find(
      (el) => (el.getAttribute("aria-label") ?? el.textContent) === name,
    );
  const click = async (el: HTMLElement | undefined) => {
    assert.ok(el, "the control exists");
    await act(async () => el.click());
    await flush();
  };
  return {
    host,
    sent,
    checks,
    logins,
    flush,
    row: (id: string) => host.querySelector<HTMLElement>(`[data-account="${id}"]`),
    button: (name: string) => find("button", name),
    click: (name: string) => click(find("button", name)),
    order: () => [...host.querySelectorAll<HTMLElement>("[data-account]")].map((el) => el.dataset.account),
    /** Every button of a row, without its drag handle. */
    actions: (id: string) =>
      [...host.querySelectorAll(`[data-account="${id}"] button`)]
        .map((el) => el.getAttribute("aria-label") ?? el.textContent ?? "")
        .filter((name) => !name.includes(": ")),
    /** Move an account with the keys of its drag handle. */
    move: async (name: string, key: "ArrowUp" | "ArrowDown") => {
      const handle = [...host.querySelectorAll("button")].find((el) =>
        el.getAttribute("aria-label")?.startsWith(`${name}: `),
      );
      assert.ok(handle, `no drag handle for ${name}`);
      await act(async () => {
        handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, altKey: true, bubbles: true }));
      });
      await flush();
    },
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const first: CliAccount = { id: "first", name: "", default: true, paused: false };
const work: CliAccount = { id: "work", name: "Work", default: false, paused: false };

void test("each account shows its own state, and a CLI that is not installed is left out", async () => {
  const more = [
    { ...work, paused: true },
    { ...work, id: "full", limited: true },
  ];
  const m = await mount([first, ...more], { first: true, work: false, full: null });
  try {
    assert.match(m.row("first")?.textContent ?? "", /Account 1Signed in$/);
    assert.match(m.row("work")?.textContent ?? "", /Account 2WorkNot signed in· Paused$/);
    assert.match(m.row("full")?.textContent ?? "", /Account 3WorkSign-in status not known$/);
    assert.equal(m.host.querySelectorAll('[role="group"]').length, 1);
  } finally {
    await m.unmount();
  }
});

void test("a row offers only its sign-in or its sign-out", async () => {
  const other = { ...work, id: "other" };
  const m = await mount([first, work, other], { first: true, work: false, other: null });
  try {
    assert.deepEqual(m.actions("first"), ["Sign out"]);
    assert.deepEqual(m.actions("work"), ["Sign in"]);
    assert.deepEqual(m.actions("other"), ["Sign in", "Sign out"]);
  } finally {
    await m.unmount();
  }
});

void test("an account takes a color of its own and gives it back", async () => {
  engineRows = [
    { account: "claudeAgent", installed: true, signIn: "signed_in", color: null, mark: "Early Access" },
    { account: "claudeAgent-work", installed: true, signIn: "signed_in", color: "#112233", mark: null },
  ];
  const m = await mount([first, work], { first: true, work: true });
  const color = (id: string) => m.row(id)?.querySelector<HTMLElement>("[data-account-color]")?.dataset.accountColor;
  const pick = async (id: string, ...values: string[]) => {
    const input = m.row(id)!.querySelector<HTMLInputElement>('input[type="color"]')!;
    await act(async () => {
      for (const value of values) {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      }
    });
  };
  try {
    assert.equal(color("first"), undefined);
    assert.equal(color("work"), "#112233");
    assert.match(m.row("first")?.textContent ?? "", /Early access/);
    assert.doesNotMatch(m.row("work")?.textContent ?? "", /Early access/);
    // The picker sends each color on the way; only the last one must stay.
    await pick("first", "#aa0000", "#bb0000", "#cc0000");
    await m.flush();
    assert.equal(color("first"), "#cc0000");
    assert.deepEqual(colors.at(-1), ["claudeAgent", "#cc0000"]);
    assert.equal(colors.length, 2);
    colorFails = true;
    await pick("first", "#dd0000");
    await m.flush();
    assert.equal(color("first"), "#cc0000");
    colorFails = false;
    await m.click("Account 2: Remove the color");
    assert.equal(color("work"), undefined);
    assert.deepEqual(colors.at(-1), ["claudeAgent-work", null]);
  } finally {
    await m.unmount();
  }
});

void test("a move saves the whole order, and the numbers follow it", async () => {
  const m = await mount([first, work, { ...work, id: "third", name: "Third" }]);
  try {
    await m.move("Account 3", "ArrowUp");
    assert.deepEqual(m.sent, [
      {
        method: "PUT",
        path: "/local/host-cli/accounts/claude-code/order",
        body: { accounts: ["first", "third", "work"] },
      },
    ]);
    assert.deepEqual(m.order(), ["first", "third", "work"]);
    assert.match(m.row("third")?.textContent ?? "", /^Account 2Third/);
    // The ends of the list have no place to move to.
    await m.move("Account 1", "ArrowUp");
    await m.move("Account 3", "ArrowDown");
    assert.equal(m.sent.length, 1);
  } finally {
    await m.unmount();
  }
});

void test("OpenCode names the account of its runs and terminal tabs by its present number", async () => {
  const line = "Runs and terminal tabs always use Account";
  const m = await mount([first, work], {}, undefined, "opencode");
  try {
    assert.ok(m.host.textContent?.includes(`${line} 1.`));
    await m.move("Account 2", "ArrowUp");
    assert.deepEqual(m.order(), ["work", "first"]);
    assert.ok(m.host.textContent?.includes(`${line} 2.`));
  } finally {
    await m.unmount();
  }
  for (const [rows, provider] of [
    [[first], "opencode"],
    [[first, work], "pi"],
  ] as const) {
    const other = await mount([...rows], {}, undefined, provider);
    try {
      assert.equal(other.host.textContent?.includes(line), false);
    } finally {
      await other.unmount();
    }
  }
});

void test("a move back before the first save returns is saved too", async () => {
  const m = await mount([first, work]);
  const answer = globalThis.fetch;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  globalThis.fetch = async (...call) => {
    await held;
    return answer(...call);
  };
  try {
    await m.move("Account 2", "ArrowUp");
    await m.move("Account 1", "ArrowDown");
    release();
    await m.flush();
    assert.deepEqual(
      m.sent.map(({ body }) => body),
      [{ accounts: ["work", "first"] }, { accounts: ["first", "work"] }],
    );
    assert.deepEqual(m.order(), ["first", "work"]);
  } finally {
    await m.unmount();
  }
});

/** Hold each save until its release; a save in `failed` (1 is the first) gets an error. */
function holdSaves(failed: number[] = []) {
  const answer = globalThis.fetch;
  const releases: Array<() => void> = [];
  globalThis.fetch = async (input, init) => {
    if (init?.method !== "PUT") return answer(input, init);
    const nth = await new Promise<number>((resolve) => {
      const own = releases.length + 1;
      releases.push(() => resolve(own));
    });
    if (failed.includes(nth)) return new Response(JSON.stringify({ detail: "unknown_account" }), { status: 409 });
    return answer(input, init);
  };
  return releases;
}

void test("a save that returns does not undo a later move that is still on its way", async () => {
  const m = await mount([first, work, { ...work, id: "third", name: "Third" }]);
  const releases = holdSaves();
  try {
    await m.move("Account 3", "ArrowUp");
    await m.move("Account 2", "ArrowUp");
    releases[0]!();
    await m.flush();
    assert.deepEqual(m.order(), ["third", "first", "work"]);
    // The next move starts from the order on the screen.
    await m.move("Account 3", "ArrowUp");
    releases[1]!();
    await m.flush();
    releases[2]!();
    await m.flush();
    assert.deepEqual(m.sent.at(-1)?.body, { accounts: ["third", "work", "first"] });
    assert.deepEqual(m.order(), ["third", "work", "first"]);
  } finally {
    await m.unmount();
  }
});

for (const [failed, after, end] of [
  [1, ["third", "first", "work"], ["third", "first", "work"]],
  [2, ["third", "first", "work"], ["first", "third", "work"]],
] as const) {
  void test(`the true order shows after save ${failed} of two fails`, async () => {
    const m = await mount([first, work, { ...work, id: "third", name: "Third" }]);
    const releases = holdSaves([failed]);
    try {
      await m.move("Account 3", "ArrowUp");
      await m.move("Account 2", "ArrowUp");
      releases[0]!();
      await m.flush();
      assert.deepEqual(m.order(), after);
      releases[1]!();
      await m.flush();
      assert.deepEqual(m.order(), end);
    } finally {
      await m.unmount();
    }
  });
}

void test("an order that the backend refuses goes back", async () => {
  const m = await mount([first, work], {}, "unknown_account");
  try {
    await m.move("Account 2", "ArrowUp");
    assert.equal(m.sent.length, 1);
    assert.deepEqual(m.order(), ["first", "work"]);
  } finally {
    await m.unmount();
  }
});

void test("one account alone has nothing to drag", async () => {
  const m = await mount([first], { first: true });
  try {
    assert.equal(m.host.querySelectorAll("[data-account] button").length, 1);
  } finally {
    await m.unmount();
  }
});

void test("a new account asks for no name and opens its own sign-in", async () => {
  const m = await mount([first], { first: true, new: false });
  try {
    await m.click("Add account");
    assert.deepEqual(m.sent, [
      { method: "POST", path: "/local/host-cli/accounts", body: { provider: "claude-code" } },
    ]);
    const row = m.row("new");
    assert.ok(row);
    assert.match(row.textContent ?? "", /Account 2/);
    assert.deepEqual([...new Set(m.logins)], ["claude-code@new"], "the sign-in starts by itself");
    // The plain command would sign the CLI's own account in.
    assert.doesNotMatch(row.textContent ?? "", /claude-code login/);
    assert.ok(!m.host.querySelector("input"));
  } finally {
    await m.unmount();
  }
});

void test("accounts are numbered in their order, and show their email when it is known", async () => {
  const added = (id: string, name = ""): CliAccount => ({ id, name, default: false, paused: false });
  const m = await mount([first, added("a"), added("b", "me@example.com"), added("c")]);
  try {
    const shown = ["first", "a", "b", "c"].map((id) => m.row(id)?.querySelector("p")?.textContent);
    assert.deepEqual(shown, ["Account 1", "Account 2", "Account 3", "Account 4"]);
    assert.match(m.row("b")?.textContent ?? "", /me@example\.com/);
  } finally {
    await m.unmount();
  }
});

void test("each account signs in under its own id, the first one too", async () => {
  const m = await mount([first, work], { first: false, work: false });
  try {
    const signIn = (id: string) => [...m.row(id)!.querySelectorAll("button")].find((b) => b.getAttribute("aria-label") === "Sign in");
    for (const id of ["first", "work"]) {
      await act(async () => signIn(id)!.click());
      await act(async () => {
        for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
      });
    }
    assert.deepEqual([...new Set(m.logins)], ["claude-code@first", "claude-code@work"]);
  } finally {
    await m.unmount();
  }
});

for (const id of ["work", "first"])
  void test(`a finished sign-in of ${id} offers no second one and keeps the focus`, async () => {
    const signedIn: Record<string, boolean> = { first: true, work: true, [id]: false };
    const m = await mount([first, work], signedIn);
    const inRow = (name: RegExp) =>
      [...m.row(id)!.querySelectorAll("button")].find((b) => name.test(b.getAttribute("aria-label") ?? b.textContent ?? ""));
    let release = () => {};
    loginRefusal = null;
    try {
      gate = new Promise((resolve) => {
        release = resolve;
      });
      await act(async () => inRow(/^Sign in$/)!.click());
      await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
      assert.ok(!inRow(/Press Enter|Cancel/), "the sign-in closed");
      assert.ok(!inRow(/^Sign in$/), "no second sign-in");
      const focused = () => document.activeElement === m.row(id)!.querySelector('[tabindex="-1"]');
      assert.ok(focused(), "the row takes the focus");
      signedIn[id] = true;
      release();
      await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
      assert.match(m.row(id)?.textContent ?? "", /Signed in/);
      assert.ok(focused(), "the focus stays");
    } finally {
      release();
      gate = undefined;
      loginRefusal = "start_failed";
      await m.unmount();
    }
  });

void test("a new email shows after one check of each account", async () => {
  emails = { work: "new@example.com" };
  const m = await mount([first, work], { first: true, work: true });
  try {
    await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 30)));
    assert.match(m.row("work")?.textContent ?? "", /new@example\.com/);
    assert.deepEqual(m.checks.sort(), ["first", "work"]);
  } finally {
    emails = {};
    await m.unmount();
  }
});

void test("a sign-in with the email of another account says so", async () => {
  const { toast } = await import("react-toastify");
  const said: unknown[] = [];
  const info = toast.info;
  toast.info = ((text: unknown) => said.push(text)) as unknown as typeof toast.info;
  const signedIn: Record<string, boolean> = { first: true, work: false };
  loginRefusal = null;
  const m = await mount([{ ...first, name: "me@example.com" }, work], signedIn);
  const button = (name: RegExp) =>
    [...m.row("work")!.querySelectorAll("button")].find((b) => name.test(b.getAttribute("aria-label") ?? b.textContent ?? ""))!;
  try {
    signedIn.work = true;
    emails = { work: "me@example.com" };
    await act(async () => button(/^Sign in$/).click());
    await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 30)));
    assert.deepEqual(said, ["Another account here is already signed in as me@example.com."]);
  } finally {
    emails = {};
    loginRefusal = "start_failed";
    toast.info = info;
    await m.unmount();
  }
});

void test("a provider list that does not load shows an error with a retry", async () => {
  providersFail = true;
  const view = await mount([first, work], { first: true });
  const alert = view.host.querySelector("[role=alert]");
  assert.ok(alert);
  providersFail = false;
  await act(async () => alert.querySelector("button")!.click());
  await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 30)));
  assert.ok(!view.host.querySelector("[role=alert]"));
  assert.ok(view.row("work"));
  await view.unmount();
});

void test("a finished sign-in tells the rest of the app", async () => {
  const signedIn: Record<string, boolean> = { first: true, work: false };
  const view = await mount([first, work], signedIn);
  const button = (name: RegExp) =>
    [...view.row("work")!.querySelectorAll("button")].find((b) => name.test(b.getAttribute("aria-label") ?? b.textContent ?? ""))!;
  let changes = 0;
  const count = () => changes++;
  window.addEventListener("skynet:cli-accounts-changed", count);
  loginRefusal = null;
  try {
    signedIn.work = true;
    await act(async () => button(/^Sign in$/).click());
    assert.equal(changes, 1);
  } finally {
    loginRefusal = "start_failed";
    window.removeEventListener("skynet:cli-accounts-changed", count);
    await view.unmount();
  }
});

/** Count the accounts events while `run` runs. */
async function countChanges(run: (changes: () => number) => Promise<void>) {
  let changes = 0;
  const count = () => changes++;
  window.addEventListener("skynet:cli-accounts-changed", count);
  try {
    await run(() => changes);
  } finally {
    window.removeEventListener("skynet:cli-accounts-changed", count);
  }
}

void test("a sign-in that ended over a page reload tells the rest of the app once", async () => {
  await countChanges(async (changes) => {
    const before = await mount([first, work], { first: true, work: false });
    await before.unmount();
    for (let load = 0; load < 2; load += 1) {
      const view = await mount([first, work], { first: true, work: true });
      assert.match(view.row("work")?.textContent ?? "", /Signed in/);
      await view.unmount();
      assert.equal(changes(), 1);
    }
  });
});

void test("a first load tells the rest of the app nothing", async () => {
  await countChanges(async (changes) => {
    const view = await mount([first, { ...work, id: "other" }, work], { first: true, other: false });
    await view.unmount();
    assert.equal(changes(), 0);
  });
});

void test("a sign-out tells the rest of the app once, also on the next load", async () => {
  for (const refuse of [undefined, "sign_out_failed"]) {
    window.sessionStorage.clear();
    await countChanges(async (changes) => {
      const signedIn: Record<string, boolean> = { first: true, work: true };
      const view = await mount([first, work], signedIn, refuse);
      const button = view.row("work")!.querySelector<HTMLElement>('button[aria-label="Sign out"]');
      signedIn.work = false;
      await act(async () => button!.click());
      await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
      assert.deepEqual(
        view.sent.map(({ method, path }) => `${method} ${path}`),
        ["POST /local/host-cli/accounts/claude-code/work/logout"],
      );
      assert.match(view.row("work")?.textContent ?? "", /Not signed in/);
      await view.unmount();
      await (await mount([first, work], signedIn)).unmount();
      assert.equal(changes(), 1, refuse);
    });
  }
});

void test("a CLI with one account shows it in the same row, with no way to add one", async () => {
  own = { signed_in: true, ready: true, sign_out: false };
  for (const provider of ["muse", "kiro", "copilot", "acp:kimi-code"]) {
    const m = await mount([], {}, undefined, provider);
    try {
      assert.match(m.row("first")?.textContent ?? "", /^Account 1Signed in$/);
      assert.ok(!m.button("Add account"));
      // Signed in, and no sign-out that Skynet can do.
      assert.deepEqual(m.actions("first"), []);
    } finally {
      await m.unmount();
    }
  }
});

void test("a CLI that works with no known sign-in says it is ready and offers a sign-in", async () => {
  for (const signed_in of [null, false]) {
    own = { signed_in, ready: true };
    const m = await mount([], {}, undefined, "muse");
    try {
      assert.match(m.row("first")?.textContent ?? "", /^Account 1Ready$/);
      assert.deepEqual(m.actions("first"), ["Sign in"]);
    } finally {
      await m.unmount();
    }
  }
});

void test("a CLI with one account signs in under its plain id", async () => {
  own = { signed_in: false, ready: false };
  const m = await mount([], {}, undefined, "muse");
  try {
    assert.deepEqual(m.actions("first"), ["Sign in"]);
    await m.click("Sign in");
    assert.deepEqual([...new Set(m.logins)], ["muse"]);
  } finally {
    await m.unmount();
  }
});

void test("an agent that does not say who is signed in can still sign out", async () => {
  own = { signed_in: null, ready: true, sign_out: true };
  const m = await mount([], {}, undefined, "acp:kimi-code");
  try {
    assert.deepEqual(m.actions("first"), ["Sign in", "Sign out"]);
    await m.click("Sign out");
    assert.deepEqual(m.sent, [
      { method: "POST", path: "/local/host-cli/providers/acp:kimi-code/logout", body: null },
    ]);
    assert.deepEqual(m.actions("first"), ["Sign in"]);
  } finally {
    await m.unmount();
  }
});

void test("a CLI with one account signs out through its own route", async () => {
  own = { signed_in: true, ready: true, sign_out: true };
  const m = await mount([], {}, undefined, "kiro");
  try {
    assert.deepEqual(m.actions("first"), ["Sign out"]);
    await m.click("Sign out");
    assert.deepEqual(m.sent, [{ method: "POST", path: "/local/host-cli/providers/kiro/logout", body: null }]);
    assert.match(m.row("first")?.textContent ?? "", /Not signed in/);
    assert.deepEqual(m.actions("first"), ["Sign in"]);
  } finally {
    await m.unmount();
  }
});

const AGENT = {
  account: "acp-example",
  name: "Example",
  installed: true,
  signIn: "unknown",
  color: null,
  mark: null,
  takesModelServers: true,
  signInAddress: null,
};
const type = (el: HTMLElement | null | undefined, value: string) =>
  act(async () => {
    assert.ok(el, "the field exists");
    const proto = el.tagName === "TEXTAREA" ? dom.window.HTMLTextAreaElement : dom.window.HTMLInputElement;
    Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
const asked = (name: string) => engineCalls.filter(([method]) => method === name).map(([, args]) => args);

void test("an agent's model servers load when the user opens them, and its headers never come back", async () => {
  engineRows = [AGENT];
  engineAnswers = {
    modelServers: [
      { id: "main", protocols: ["openai"], required: true, current: { protocol: "openai", address: "https://one.test/v1" } },
      { id: "extra", protocols: ["openai"], required: false, current: { protocol: "openai", address: "https://two.test/v1" } },
    ],
    setModelServer: null,
    disableModelServer: null,
  };
  const m = await mount([first], {}, undefined, "acp:example");
  const form = (id: string) => m.host.querySelector<HTMLFormElement>(`[data-model-server="${id}"]`);
  const submit = async (id: string) => {
    await act(async () => {
      form(id)!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    await m.flush();
  };
  try {
    assert.deepEqual(asked("modelServers"), []);
    await m.click("The agent's model servers");
    assert.deepEqual(asked("modelServers"), [["acp-example"]]);
    assert.match(form("main")!.textContent!, /Required/);
    assert.doesNotMatch(form("main")!.textContent!, /Turn off/);
    await type(form("extra")!.querySelector("input"), "file:///etc");
    await submit("extra");
    assert.match(form("extra")!.textContent!, /Enter a full address/);
    await type(form("extra")!.querySelector("input"), "https://three.test/v1");
    await type(form("extra")!.querySelector("textarea"), "no colon");
    await submit("extra");
    assert.deepEqual(asked("setModelServer"), []);
    await type(form("extra")!.querySelector("textarea"), "X-Key: made:up");
    await submit("extra");
    assert.deepEqual(asked("setModelServer"), [
      [{ account: "acp-example", server: "extra", protocol: "openai", address: "https://three.test/v1", headers: { "X-Key": "made:up" } }],
    ]);
    assert.equal(form("extra")!.querySelector("textarea")!.value, "");
    await m.click("Turn off");
    assert.deepEqual(asked("disableModelServer"), []);
    await act(async () => {
      [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')]
        .find((button) => button.textContent === "Turn off")!
        .click();
    });
    await m.flush();
    assert.deepEqual(asked("disableModelServer"), [["acp-example", "extra"]]);
  } finally {
    await m.unmount();
  }
});

void test("a saved model server keeps the text that the user typed for another one", async () => {
  engineRows = [AGENT];
  const servers = ["main", "extra"].map((id) => ({
    id,
    protocols: ["openai"],
    required: false,
    current: { protocol: "openai", address: `https://${id}.test/v1` },
  }));
  engineAnswers = { modelServers: servers, setModelServer: null };
  const m = await mount([first], {}, undefined, "acp:example");
  const field = (id: string) => m.host.querySelector<HTMLInputElement>(`[data-model-server="${id}"] input`)!;
  try {
    await m.click("The agent's model servers");
    await type(field("extra"), "https://typed.test/v1");
    await type(field("main"), "https://new.test/v1");
    engineAnswers.modelServers = [
      { ...servers[0], current: { protocol: "openai", address: "https://normal.test/v1" } },
      servers[1],
    ];
    await act(async () => {
      field("main").form!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    await m.flush();
    assert.equal(asked("modelServers").length, 2);
    assert.equal(field("main").value, "https://normal.test/v1", "the saved address of the agent shows");
    assert.equal(field("extra").value, "https://typed.test/v1");
  } finally {
    await m.unmount();
  }
});

void test("an agent without such a list offers no model servers", async () => {
  engineRows = [{ ...AGENT, takesModelServers: false }];
  const m = await mount([first], {}, undefined, "acp:example");
  try {
    assert.ok(m.row("first"));
    assert.equal(m.button("The agent's model servers"), undefined);
  } finally {
    await m.unmount();
  }
});

void test("the page that an agent asks for opens only with a click, and only a web page opens", async () => {
  const signInAddress = { id: "one", url: "https://sign-in.test/go", message: "Sign in first", expiresAt: null };
  engineRows = [{ ...AGENT, signInAddress }];
  engineAnswers = { acceptSignInAddress: false };
  const opened: unknown[] = [];
  dom.window.open = ((...args: unknown[]) => (opened.push(args), null)) as typeof dom.window.open;
  let m = await mount([first], {}, undefined, "acp:example");
  try {
    assert.match(m.host.textContent!, /Sign in first/);
    assert.match(m.host.textContent!, /https:\/\/sign-in\.test\/go/);
    assert.deepEqual(opened, []);
    await m.click("Open the page");
    assert.deepEqual(opened, [["https://sign-in.test/go", "_blank", "noopener,noreferrer"]]);
    assert.deepEqual(asked("acceptSignInAddress"), [["acp-example", "one"]]);
    assert.match(m.host.textContent!, /does not wait for this page/);
    engineAnswers = { acceptSignInAddress: true };
    await m.click("Open the page");
    assert.equal(m.button("Open the page"), undefined);
  } finally {
    await m.unmount();
  }
  engineRows = [{ ...AGENT, signInAddress: { ...signInAddress, url: "javascript:alert(1)" } }];
  m = await mount([first], {}, undefined, "acp:example");
  try {
    assert.match(m.host.textContent!, /javascript:alert/);
    assert.equal(m.button("Open the page"), undefined);
  } finally {
    await m.unmount();
  }
});

void test("only a download of the engine itself can be deleted, after a question", async () => {
  engineRows = [{ account: "codex", name: "Codex", installed: true, signIn: "signed_in" }];
  engineAnswers = { canRemoveInstall: false };
  let m = await mount([first], {}, undefined, "codex-cli");
  const remove = () =>
    [...m.host.querySelectorAll("button")].find((button) => button.textContent?.startsWith("Delete the download"));
  try {
    assert.equal(remove(), undefined);
  } finally {
    await m.unmount();
  }
  engineAnswers = { canRemoveInstall: true, removeInstall: null };
  m = await mount([first], {}, undefined, "codex-cli");
  try {
    await act(async () => remove()!.click());
    assert.deepEqual(asked("removeInstall"), []);
    await m.click("Delete");
    assert.deepEqual(asked("removeInstall"), [["codex"]]);
    assert.equal(remove(), undefined);
  } finally {
    await m.unmount();
  }
});

void test("an account shows its folders, and a CLI that waits for a restart says so", async () => {
  const folders = { home: "/example/shared", shadowHome: "/example/own" };
  const codex = { account: "codex", name: "Codex", installed: true, signIn: "signed_in", folders };
  for (const installedVersion of ["2.0.0", "1.0.0"]) {
    engineRows = [{ ...codex, version: "1.0.0", installedVersion }];
    const m = await mount([first], {}, undefined, "codex-cli");
    try {
      const shown = m.row("first")!.textContent!;
      assert.ok(shown.includes("/example/shared") && shown.includes("/example/own"));
      assert.equal(shown.includes("Version 2.0.0 is installed"), installedVersion === "2.0.0");
    } finally {
      await m.unmount();
    }
  }
});

void test("a sign-in that stopped halfway goes away only after a question", async () => {
  engineRows = [{ account: "codex", name: "Codex", installed: true, signIn: "signed_in" }];
  engineAnswers = { unfinishedSignIns: [{ id: "one", name: "half@example.com" }] };
  const m = await mount([first], {}, undefined, "codex-cli");
  const inDialog = () =>
    [...document.querySelectorAll<HTMLElement>('[role="alertdialog"] button, [role="dialog"] button')].find(
      (button) => button.textContent === "Remove the sign-in",
    )!;
  try {
    assert.match(m.host.textContent!, /half@example\.com/);
    await m.click("Remove the sign-in");
    assert.deepEqual(asked("removeSignIn"), []);
    // The engine refuses: the row stays.
    await act(async () => inDialog().click());
    await m.flush();
    assert.deepEqual(asked("removeSignIn"), [["codex", "one"]]);
    assert.match(m.host.textContent!, /half@example\.com/);
    engineAnswers = { ...engineAnswers, removeSignIn: null };
    await m.click("Remove the sign-in");
    await act(async () => inDialog().click());
    await m.flush();
    assert.doesNotMatch(m.host.textContent!, /half@example\.com/);
  } finally {
    await m.unmount();
  }
});
