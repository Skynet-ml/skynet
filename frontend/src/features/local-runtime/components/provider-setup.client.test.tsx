/*
 * Mounts the setup list in jsdom. provider-setup.render.test.ts spawns it
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { PROVIDERS_CHANGED_EVENT, type HostCliProvider } from "../lib/add-provider";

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
const { AddProviderDialog, AddProviderWizard, ProviderSetupList } = await import("./ProviderSetup");
const { act } = React;

after(() => dom.window.close());

type Choice = { enabled: boolean; label: string | null };
type HeldPut = { body: Choice; release: (status?: number) => void };

function row(id: string, name: string, kind: HostCliProvider["kind"] = "cli"): HostCliProvider {
  return {
    id,
    name,
    label: null,
    kind,
    binary: id,
    installed: true,
    enabled: true,
    added: kind === "acp",
    login_command: null,
    install_command: null,
    install_url: null,
    description: null,
  };
}

/** Mount the list on a fake backend that holds each PUT until the test releases it. */
async function mount() {
  let rows = [
    row("claude-code", "Claude"),
    row("codex-cli", "Codex"),
    row("acp:goose", "Goose", "acp"),
  ];
  const puts: HeldPut[] = [];
  globalThis.fetch = async (input, init) => {
    if (init?.method === "PUT") {
      const id = decodeURIComponent(String(input).split("/").pop() ?? "");
      const body = JSON.parse(String(init.body)) as Choice;
      const status = await new Promise<number>((resolve) => {
        puts.push({ body, release: (code = 200) => resolve(code) });
      });
      if (status !== 200) return new Response("{}", { status });
      rows = rows.map((p) => (p.id === id ? { ...p, ...body, added: true } : p));
    }
    return new Response(JSON.stringify({ providers: rows }), { status: 200 });
  };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const flush = () =>
    act(async () => {
      for (let i = 0; i < 10; i++) await new Promise((resolve) => setImmediate(resolve));
    });
  await act(async () => root.render(<ProviderSetupList />));
  await flush();
  const button = (name: string) => {
    const found = [...host.querySelectorAll("button")].find(
      (b) => (b.getAttribute("aria-label") ?? b.textContent) === name,
    );
    assert.ok(found, `no "${name}" button`);
    return found;
  };
  return {
    puts,
    button,
    click: async (name: string) => {
      await act(async () => button(name).click());
      await flush();
    },
    release: async (put: HeldPut, status?: number) => {
      put.release(status);
      await flush();
    },
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const ROW_CONTROLS = [
  "Configure Claude",
  "Use Claude in chats",
  "Configure Codex",
  "Use Codex in chats",
  "Configure Goose",
  "Remove Goose",
  "Use Goose in chats",
];

// This test runs first: it needs the module's provider cache still empty.
void test("the add-provider dialog preloads its lists and opens complete, with no loading state", async () => {
  let fetches = 0;
  let registryFetches = 0;
  let fail = false;
  let hold: (() => void) | null = null;
  globalThis.fetch = async (input) => {
    // The wizard's registry search is not the provider list.
    if (String(input).includes("/registry")) {
      registryFetches += 1;
      return new Response(JSON.stringify({ agents: [] }), { status: 200 });
    }
    // Provider logos are not the list either.
    if (String(input).includes("/models/logos/")) return new Response("<svg/>", { status: 200 });
    fetches += 1;
    await new Promise<void>((resolve) => (hold = resolve));
    if (fail) return new Response("{}", { status: 500 });
    return new Response(JSON.stringify({ providers: [row("claude-code", "Claude")] }), {
      status: 200,
    });
  };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const flush = () =>
    act(async () => {
      for (let i = 0; i < 10; i++) await new Promise((resolve) => setImmediate(resolve));
    });
  const render = async (open: boolean) => {
    await act(async () => root.render(<AddProviderDialog open={open} onOpenChange={() => {}} />));
    await flush();
  };
  const release = async () => {
    hold?.();
    hold = null;
    await flush();
  };
  const loading = () =>
    [...document.querySelectorAll('[role="status"]')].some(
      (node) => node.textContent === "Loading providers…",
    );
  const dialog = () => document.querySelector('[role="dialog"]');
  const radio = () => document.querySelector('[role="radio"]');
  const alert = () => document.querySelector('[role="alert"]');
  try {
    await render(false);
    assert.equal(fetches, 1, "the closed dialog preloads the provider list");
    assert.equal(registryFetches, 1, "the closed dialog preloads the registry's first page");
    assert.equal(dialog(), null);

    await render(true);
    assert.equal(fetches, 1, "an open during the preload shares it");
    assert.equal(dialog(), null, "the dialog waits for the list instead of showing a loading state");
    await release();
    assert.ok(dialog());
    assert.ok(radio(), "the dialog opens with the list");
    assert.equal(loading(), false);

    await render(false);
    await render(true);
    assert.equal(fetches, 2, "each open loads a fresh list");
    assert.ok(radio(), "a reopen shows the last list at once");
    assert.equal(loading(), false);
    await release();
    assert.ok(radio());

    await render(false);
    fail = true;
    await render(true);
    assert.equal(fetches, 3);
    await release();
    assert.ok(alert(), "a failed load shows the error");

    await render(false);
    fail = false;
    await render(true);
    assert.equal(fetches, 4, "a reopen after an error tries again");
    assert.ok(alert(), "the error stays until the new load succeeds");
    assert.equal(loading(), false);
    await release();
    assert.equal(alert(), null);
    assert.ok(radio());
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

void test("every row locks while one saves, and Configure then keeps the saved choice", async () => {
  const list = await mount();
  await list.click("Use Codex in chats");
  assert.equal(list.puts[0]?.body.enabled, false);
  for (const name of ROW_CONTROLS) assert.ok(list.button(name).disabled, `${name} is open`);

  await list.release(list.puts[0]!);
  for (const name of ROW_CONTROLS) assert.ok(!list.button(name).disabled, `${name} is locked`);
  // Configure opens on the Sign in step, so Save is the only step left.
  await list.click("Configure Codex");
  await list.click("Save");
  assert.deepEqual(list.puts[1]?.body, { enabled: false, label: null });
  await list.release(list.puts[1]!);
  await list.unmount();
});

void test("a failed save unlocks every row", async () => {
  const list = await mount();
  await list.click("Use Codex in chats");
  await list.release(list.puts[0]!, 500);
  for (const name of ROW_CONTROLS) assert.ok(!list.button(name).disabled, `${name} is locked`);
  await list.unmount();
});

void test("an installed agent with no saved choice still offers Remove", async () => {
  let rows = [{ ...row("acp:devin", "Devin", "acp"), added: false }];
  const deletes: string[] = [];
  globalThis.fetch = async (input, init) => {
    if (init?.method === "DELETE") {
      const id = decodeURIComponent(String(input).split("/").pop() ?? "");
      deletes.push(id);
      rows = rows.filter((p) => p.id !== id);
    }
    return new Response(JSON.stringify({ providers: rows }), { status: 200 });
  };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const flush = () =>
    act(async () => {
      for (let i = 0; i < 10; i++) await new Promise((resolve) => setImmediate(resolve));
    });
  const remove = () =>
    [...host.querySelectorAll("button")].find(
      (b) => b.getAttribute("aria-label") === "Remove Devin",
    );
  try {
    await act(async () => root.render(<ProviderSetupList />));
    await flush();
    const button = remove();
    assert.ok(button, 'no "Remove Devin" button');
    await act(async () => button.click());
    await flush();
    assert.deepEqual(deletes, ["acp:devin"]);
    assert.equal(remove(), undefined);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

void test("the arrow keys move the provider choice and its one Tab stop", async () => {
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ agents: [], providers: [] }), { status: 200 });
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  await act(async () =>
    root.render(
      <AddProviderWizard
        providers={[
          row("claude-code", "Claude"),
          row("codex-cli", "Codex"),
          row("antigravity", "Antigravity"),
          row("kiro", "Kiro"),
        ]}
        save={async () => {}}
        onDone={() => {}}
        onCancel={() => {}}
      />,
    ),
  );
  const radios = () => [...host.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
  const state = () =>
    radios().map((r) => `${r.textContent}:${r.getAttribute("aria-checked")}:${r.tabIndex}`);
  const press = async (key: string) => {
    await act(async () => {
      document.activeElement!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
      );
    });
  };
  try {
    // Kiro is not a top provider, so it is search only and has no radio.
    assert.deepEqual(state(), ["Claude:false:0", "Codex:false:-1", "Antigravity:false:-1"]);
    radios()[0]!.focus();
    await press("ArrowDown");
    assert.deepEqual(state(), ["Claude:false:-1", "Codex:true:0", "Antigravity:false:-1"]);
    assert.equal(document.activeElement, radios()[1]);
    await press("ArrowRight");
    assert.equal(document.activeElement, radios()[2]);
    await press("ArrowDown");
    assert.deepEqual(state(), ["Claude:true:0", "Codex:false:-1", "Antigravity:false:-1"]);
    await press("ArrowLeft");
    assert.equal(document.activeElement, radios()[2]);
    await press("Home");
    assert.equal(document.activeElement, radios()[0]);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

void test("a finished install marks the CLI installed once and does not loop", async () => {
  const opencode: HostCliProvider = {
    ...row("opencode", "OpenCode"),
    installed: false,
    enabled: false,
    install_command: "opencode-install",
  };
  let versionChecks = 0;
  globalThis.fetch = async (input) => {
    if (String(input).endsWith("/cli-usage/updates")) versionChecks += 1;
    if (String(input).includes("/install")) {
      return new Response(
        JSON.stringify({
          provider: "opencode",
          kind: "install",
          mode: "agent",
          status: "done",
          method: "",
          url: null,
          user_code: null,
          exit_code: 0,
          error: null,
        }),
        { status: 200 },
      );
    }
    return new Response("{}", { status: 200 });
  };
  let changes = 0;
  const onChange = () => (changes += 1);
  window.addEventListener(PROVIDERS_CHANGED_EVENT, onChange);
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  try {
    await act(async () =>
      root.render(
        <AddProviderWizard
          providers={[opencode]}
          initial={opencode}
          save={async () => {}}
          onDone={() => {}}
          onCancel={() => {}}
        />,
      ),
    );
    const start = [...host.querySelectorAll("button")].find((b) =>
      (b.textContent ?? "").includes("install OpenCode"),
    );
    assert.ok(start, "no install button");
    await act(async () => {
      start.click();
      for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
    });
    assert.equal(changes, 1);
    assert.equal(versionChecks, 1, "the install makes the known CLI versions old");
  } finally {
    window.removeEventListener(PROVIDERS_CHANGED_EVENT, onChange);
    await act(async () => root.unmount());
    host.remove();
  }
});
