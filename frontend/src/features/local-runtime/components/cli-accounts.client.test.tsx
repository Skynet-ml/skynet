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
const { act } = React;

after(() => dom.window.close());
afterEach(() => dom.window.sessionStorage.clear());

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
/** Why a sign-in does not start; `no_sign_in` means that the account needs none. */
let loginRefusal = "start_failed";
/** Whether the provider list answers with an error. */
let providersFail = false;
/** The emails that a sign-in check gives, by account; the others keep the name of their row. */
let emails: Record<string, string> = {};

/** Mount the section on a fake backend; `refuse` is the reason the next change gets. */
async function mount(rows: CliAccount[], signedIn: Record<string, boolean | null> = {}, refuse?: string) {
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
      return json({ providers: [cli("claude-code", "Claude"), cli("codex-cli", "Codex", false)] });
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
      return json({ detail: loginRefusal }, 409);
    }
    if (!path.startsWith("/local/host-cli/accounts")) return json({ detail: "not here" }, 404);
    if (method !== "GET") {
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
      sent.push({ method, path, body });
      if (refuse) return json({ detail: refuse }, 409);
      const id = path.split("/").at(-1);
      if (method === "POST") {
        const account = { id: "new", name: "", default: false, paused: false };
        accounts = [...accounts, account];
        return json({ account });
      }
      if (method === "DELETE") accounts = accounts.filter((row) => row.id !== id);
      if (method === "PATCH") accounts = accounts.map((row) => (row.id === id ? { ...row, ...body } : row));
    }
    return json({
      accounts: { "claude-code": accounts, "codex-cli": [first] },
      chat: {},
    });
  };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const flush = () =>
    act(async () => {
      for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
    });
  await act(async () => root.render(<CliAccountsSection providerId="claude-code" />));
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
    row: (id: string) => host.querySelector<HTMLElement>(`[data-account="${id}"]`),
    button: (name: string) => find("button", name),
    click: (name: string) => click(find("button", name)),
    openMenu: async (name: string) => {
      const trigger = find("button", `Actions for ${name}`);
      assert.ok(trigger, `no menu for ${name}`);
      await act(async () => {
        trigger.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      return [...document.querySelectorAll('[role="menuitem"]')].map((el) => el.textContent);
    },
    pick: (name: string) => click(find('[role="menuitem"]', name)),
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const first: CliAccount = { id: "first", name: "", default: true, paused: false };
const work: CliAccount = { id: "work", name: "Work", default: false, paused: false };

void test("each account shows its own state, and a CLI that is not installed is left out", async () => {
  const m = await mount([first, { ...work, paused: true }], { first: true, work: false });
  try {
    assert.match(m.row("first")?.textContent ?? "", /Unknown.*Default · Signed in/);
    assert.match(m.row("work")?.textContent ?? "", /Work.*Paused · Not signed in/);
    assert.equal(m.host.querySelectorAll('[role="group"]').length, 1);
  } finally {
    await m.unmount();
  }
});

void test("the CLI's own account has no menu while it is signed in and the default", async () => {
  const m = await mount([first, work], { first: true, work: true });
  try {
    assert.ok(!m.button("Actions for Unknown"));
    assert.ok(m.button("Actions for Work"));
  } finally {
    await m.unmount();
  }
});

void test("a new account asks for no name, says that it starts empty and opens its own sign-in", async () => {
  const m = await mount([first], { first: true, new: false });
  try {
    await m.click("Add account");
    assert.deepEqual(m.sent, [
      { method: "POST", path: "/local/host-cli/accounts", body: { provider: "claude-code" } },
    ]);
    const row = m.row("new");
    assert.ok(row);
    assert.match(row.textContent ?? "", /New account.*none of your MCP servers, skills or settings/);
    assert.ok([...row.querySelectorAll("button")].some((b) => b.textContent === "Cancel"), "the sign-in is open");
    // The plain command would sign the CLI's own account in.
    assert.doesNotMatch(row.textContent ?? "", /claude-code login/);
    assert.ok(!m.host.querySelector("input"));
  } finally {
    await m.unmount();
  }
});

void test("a cancelled sign-in takes a new account away only when it is surely signed out", async () => {
  for (const [state, stays] of [[false, false], [true, true], [null, true]] as const) {
    const signedIn: Record<string, boolean | null> = { first: true, new: false };
    const m = await mount([first], signedIn);
    try {
      await m.click("Add account");
      signedIn.new = state;
      await m.click("Cancel");
      assert.equal(m.row("new") !== null, stays, `signed in: ${state}`);
      assert.equal(m.sent.some((change) => change.method === "DELETE"), !stays);
    } finally {
      await m.unmount();
    }
  }
});

void test("accounts show their email, and those without one are told apart", async () => {
  const added = (id: string, name = ""): CliAccount => ({ id, name, default: false, paused: false });
  const m = await mount([first, added("a"), added("b", "me@example.com"), added("c")]);
  try {
    const shown = ["first", "a", "b", "c"].map((id) => m.row(id)?.querySelector("p")?.textContent);
    assert.deepEqual(shown, ["Unknown", "New account", "me@example.com", "New account 2"]);
  } finally {
    await m.unmount();
  }
});

void test("a pause and a new default go to the backend and show in the list", async () => {
  const m = await mount([first, work], { first: true, work: true });
  try {
    await m.openMenu("Work");
    await m.pick("Pause");
    assert.deepEqual(m.sent.at(-1), {
      method: "PATCH",
      path: "/local/host-cli/accounts/claude-code/work",
      body: { paused: true },
    });
    assert.match(m.row("work")?.textContent ?? "", /New chats cannot use this account/);
    // A paused account cannot become the default.
    assert.ok(!(await m.openMenu("Work")).includes("Make default"));
  } finally {
    await m.unmount();
  }
});

void test("a removal says what it deletes and waits for the confirmation", async () => {
  const m = await mount([first, work], { first: true, work: true });
  try {
    await m.openMenu("Work");
    await m.pick("Remove");
    const dialog = document.querySelector('[role="alertdialog"], [role="dialog"]');
    assert.match(dialog?.textContent ?? "", /Remove Work\?.*moves its folder to the Trash.*chat history/);
    assert.deepEqual(m.sent, []);
    await act(async () => [...dialog!.querySelectorAll("button")].find((b) => b.textContent === "Remove")!.click());
    await act(async () => {
      for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
    });
    assert.deepEqual(m.sent, [
      { method: "DELETE", path: "/local/host-cli/accounts/claude-code/work", body: null },
    ]);
    assert.ok(!m.row("work"));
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
      const prompt = [...m.row(id)!.querySelectorAll("button")].find((b) => /Press Enter/.test(b.textContent ?? ""));
      await act(async () => prompt!.click());
      await act(async () => {
        for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
      });
    }
    assert.deepEqual([...new Set(m.logins)], ["claude-code@first", "claude-code@work"]);
  } finally {
    await m.unmount();
  }
});

void test("the keyboard focus stays in the list through a pause, an add and a removal", async () => {
  const m = await mount([first, work], { first: true, work: true, new: false });
  const settle = () => act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
  const focused = () => {
    const el = document.activeElement;
    return el?.getAttribute("aria-label") ?? el?.textContent;
  };
  try {
    await m.openMenu("Work");
    await m.pick("Pause");
    await settle();
    assert.equal(focused(), "Actions for Work");
    await m.click("Add account");
    await m.click("Cancel");
    assert.equal(focused(), "Add account");
    await m.openMenu("Work");
    await m.pick("Remove");
    const dialog = document.querySelector('[role="alertdialog"], [role="dialog"]')!;
    await act(async () => [...dialog.querySelectorAll("button")].find((b) => b.textContent === "Remove")!.click());
    await settle();
    assert.ok(!m.row("work"));
    assert.equal(focused(), "Add account");
  } finally {
    await m.unmount();
  }
});

void test("a removal that fails after the sign-out shows the account as signed out", async () => {
  const signedIn: Record<string, boolean> = { first: true, work: true };
  const m = await mount([first, work], signedIn, "trash_failed");
  try {
    await m.openMenu("Work");
    await m.pick("Remove");
    signedIn.work = false;
    const dialog = document.querySelector('[role="alertdialog"], [role="dialog"]')!;
    await act(async () => [...dialog.querySelectorAll("button")].find((b) => b.textContent === "Remove")!.click());
    await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    assert.match(m.row("work")?.textContent ?? "", /Not signed in/);
  } finally {
    await m.unmount();
  }
});

for (const [id, name] of [
  ["work", "Work"],
  ["first", "Unknown"],
] as const)
  void test(`a finished sign-in of ${id} offers no second one and keeps the focus`, async () => {
    const signedIn: Record<string, boolean> = { first: true, work: true, [id]: false };
    const m = await mount([first, work], signedIn);
    const inRow = (name: RegExp) =>
      [...m.row(id)!.querySelectorAll("button")].find((b) => name.test(b.getAttribute("aria-label") ?? b.textContent ?? ""));
    let release = () => {};
    loginRefusal = "no_sign_in";
    try {
      await act(async () => inRow(/^Sign in$/)!.click());
      gate = new Promise((resolve) => {
        release = resolve;
      });
      await act(async () => inRow(/Press Enter/)!.click());
      await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
      assert.ok(!inRow(/Press Enter|Cancel/), "the sign-in closed");
      assert.ok(!inRow(/^Sign in$/), "no second sign-in");
      assert.equal(document.activeElement?.getAttribute("aria-label"), `Actions for ${name}`);
      signedIn[id] = true;
      release();
      await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
      assert.match(m.row(id)?.textContent ?? "", /Signed in/);
      // The first account has no action left, so its menu goes away and the row takes the focus.
      const kept = id === "first" ? m.row(id) : m.button(`Actions for ${name}`);
      assert.ok(kept);
      assert.ok(document.activeElement === kept, "the focus stays");
    } finally {
      release();
      gate = undefined;
      loginRefusal = "start_failed";
      await m.unmount();
    }
  });

void test("the row takes the focus when its open menu goes away", async () => {
  let release = () => {};
  gate = new Promise((resolve) => {
    release = resolve;
  });
  const m = await mount([first], { first: true });
  try {
    assert.deepEqual(await m.openMenu("Unknown"), ["Sign in"]);
    release();
    await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    assert.ok(!m.button("Actions for Unknown"), "the menu went away");
    // The menu gives the focus back in a timer after it goes away.
    await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    assert.ok(document.activeElement === m.row("first"), "the row has the focus");
  } finally {
    release();
    gate = undefined;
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
  loginRefusal = "no_sign_in";
  const m = await mount([{ ...first, name: "me@example.com" }, work], signedIn);
  const button = (name: RegExp) =>
    [...m.row("work")!.querySelectorAll("button")].find((b) => name.test(b.getAttribute("aria-label") ?? b.textContent ?? ""))!;
  try {
    await act(async () => button(/^Sign in$/).click());
    signedIn.work = true;
    emails = { work: "me@example.com" };
    await act(async () => button(/Press Enter/).click());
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
  loginRefusal = "no_sign_in";
  try {
    await act(async () => button(/^Sign in$/).click());
    signedIn.work = true;
    await act(async () => button(/Press Enter/).click());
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

void test("a sign-out and a removal each tell the rest of the app once, also on the next load", async () => {
  for (const [item, refuse] of [["Sign out"], ["Remove"], ["Remove", "trash_failed"]] as const) {
    window.sessionStorage.clear();
    await countChanges(async (changes) => {
      const signedIn: Record<string, boolean> = { first: true, work: true };
      const view = await mount([first, work], signedIn, refuse);
      await view.openMenu("Work");
      signedIn.work = false;
      await view.pick(item);
      const dialog = document.querySelector('[role="alertdialog"], [role="dialog"]');
      const confirm = [...(dialog?.querySelectorAll("button") ?? [])].find((b) => b.textContent === item);
      await act(async () => confirm?.click());
      await act(async () => new Promise<void>((resolve) => setTimeout(resolve, 20)));
      assert.equal(view.sent.length, 1, item);
      await view.unmount();
      await (await mount([first, work], signedIn)).unmount();
      assert.equal(changes(), 1, `${item} ${refuse ?? ""}`);
    });
  }
});
