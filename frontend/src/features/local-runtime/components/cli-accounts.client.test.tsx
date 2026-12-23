/*
 * Mounts the CLI accounts section in jsdom. cli-accounts.render.test.ts spawns it
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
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
});

interface Sent {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

/** Mount the section on a fake backend; `refuse` is the reason the next change gets. */
async function mount(rows: CliAccount[], signedIn: Record<string, boolean | null> = {}, refuse?: string) {
  let accounts = rows;
  const sent: Sent[] = [];
  globalThis.fetch = async (input, init) => {
    const path = decodeURIComponent(String(input).replace("http://api.test", ""));
    const method = init?.method ?? "GET";
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (path === "/local/host-cli/providers") {
      return json({ providers: [cli("claude-code", "Claude"), cli("codex-cli", "Codex", false)] });
    }
    if (path.endsWith("/status")) return json({ signed_in: signedIn[path.split("/").at(-2)!] ?? null });
    if (!path.startsWith("/local/host-cli/accounts")) return json({ detail: "not here" }, 404);
    if (method !== "GET") {
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
      sent.push({ method, path, body });
      if (refuse) return json({ detail: refuse }, 409);
      const id = path.split("/").at(-1);
      if (method === "POST" && body) {
        const account = { id: "new", name: String(body.name), default: false, paused: false };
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
  await act(async () => root.render(<CliAccountsSection />));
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
    type: async (value: string) => {
      const input = host.querySelector("input")!;
      const set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
      await act(async () => {
        set.call(input, value);
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
      await act(async () => {
        input.form!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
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
  const m = await mount([first, { ...work, paused: true }], { first: true, work: false });
  try {
    assert.match(m.row("first")?.textContent ?? "", /This Mac.*Default · Signed in/);
    assert.match(m.row("work")?.textContent ?? "", /Work.*Paused · Not signed in/);
    assert.equal(m.host.querySelectorAll('[role="group"]').length, 1);
  } finally {
    await m.unmount();
  }
});

void test("the CLI's own account can only be renamed here", async () => {
  const m = await mount([first, work], { first: true, work: true });
  try {
    assert.deepEqual(await m.openMenu("This Mac"), ["Rename"]);
  } finally {
    await m.unmount();
  }
});

void test("a new account says that it starts empty, then opens its own sign-in", async () => {
  const m = await mount([first], { first: true, new: false });
  try {
    await m.click("Add account");
    assert.match(m.host.textContent ?? "", /none of your MCP servers, skills or settings/);
    await m.type("  Work  ");
    assert.deepEqual(m.sent, [
      { method: "POST", path: "/local/host-cli/accounts", body: { provider: "claude-code", name: "Work" } },
    ]);
    const row = m.row("new");
    assert.ok(row);
    assert.ok([...row.querySelectorAll("button")].some((b) => b.textContent === "Cancel"), "the sign-in is open");
    // The plain command would sign the CLI's own account in.
    assert.doesNotMatch(row.textContent ?? "", /claude-code login/);
    assert.equal(m.host.querySelector("input"), null);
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
    assert.equal(m.row("work"), null);
  } finally {
    await m.unmount();
  }
});

void test("a refused name keeps the form open", async () => {
  const m = await mount([first], { first: true }, "too_many");
  try {
    await m.click("Add account");
    await m.type("Work");
    assert.equal(m.sent.length, 1);
    assert.equal(m.host.querySelector("input")?.value, "Work");
  } finally {
    await m.unmount();
  }
});
