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

type HeldRemoval = { id: string; release: (status?: number) => void };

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
    own_plan: true,
  };
}

/** Mount the list on a fake backend that holds each removal until the test releases it. */
async function mount() {
  let rows = [
    row("claude-code", "Claude"),
    row("codex-cli", "Codex"),
    row("acp:goose", "Goose", "acp"),
  ];
  const removals: HeldRemoval[] = [];
  globalThis.fetch = async (input, init) => {
    if (init?.method === "DELETE") {
      const id = decodeURIComponent(String(input).split("/").pop() ?? "");
      const status = await new Promise<number>((resolve) => {
        removals.push({ id, release: (code = 200) => resolve(code) });
      });
      if (status !== 200) return new Response("{}", { status });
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
    removals,
    button,
    click: async (name: string) => {
      await act(async () => button(name).click());
      await flush();
    },
    release: async (removal: HeldRemoval, status?: number) => {
      removal.release(status);
      await flush();
    },
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const ROW_CONTROLS = ["Configure Claude", "Configure Codex", "Configure Goose", "Remove Goose"];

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
    assert.equal(
      dialog(),
      null,
      "the dialog waits for the list instead of showing a loading state",
    );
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
    assert.ok(radio(), "the last list stays with it");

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

void test("every row locks while one is removed", async () => {
  const list = await mount();
  await list.click("Remove Goose");
  assert.equal(list.removals[0]?.id, "acp:goose");
  for (const name of ROW_CONTROLS) assert.ok(list.button(name).disabled, `${name} is open`);

  await list.release(list.removals[0]!);
  for (const name of ["Configure Claude", "Configure Codex"])
    assert.ok(!list.button(name).disabled, `${name} is locked`);
  await list.unmount();
});

void test("a failed removal unlocks every row", async () => {
  const list = await mount();
  await list.click("Remove Goose");
  await list.release(list.removals[0]!, 500);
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
  // The logo tile has a <title> of its own, which a screen reader does not read.
  const name = (r: HTMLElement) => {
    const copy = r.cloneNode(true) as HTMLElement;
    for (const hidden of copy.querySelectorAll('[aria-hidden="true"]')) hidden.remove();
    return copy.textContent;
  };
  const state = () =>
    radios().map((r) => `${name(r)}:${r.getAttribute("aria-checked")}:${r.tabIndex}`);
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

void test("only an install that finishes teaches how long it takes", async () => {
  const { HostLoginTerminal } = await import("./HostLoginTerminal");
  const { layoutHint } = await import("@/shared/lib/layout-hint");
  const cli = { ...row("slow-cli", "Slow"), installed: false, install_command: "slow-install" };
  const learned = () => layoutHint<number[]>("wait:cli-install:slow-cli")?.length ?? 0;
  const install = async (body: unknown, status: number) => {
    globalThis.fetch = async () => {
      await new Promise((resolve) => setTimeout(resolve, 1100));
      return new Response(JSON.stringify(body), { status });
    };
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    try {
      await act(async () => root.render(<HostLoginTerminal provider={cli} kind="install" />));
      await act(async () => {
        host.querySelector("button")!.click();
        await new Promise((resolve) => setTimeout(resolve, 1400));
      });
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
  };
  await install({ detail: "no_sign_in" }, 409);
  assert.equal(learned(), 0, "a refusal");
  await install({ kind: "install", mode: "agent", status: "done", error: null }, 200);
  assert.equal(learned(), 1, "a finished install");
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

void test("a list load that started before a removal does not bring the row back", async () => {
  const view = await mount();
  const rows = [row("claude-code", "Claude"), row("acp:goose", "Goose", "acp")];
  let releaseOld = () => {};
  let loads = 0;
  globalThis.fetch = async (_input, init) => {
    const list = (providers: HostCliProvider[]) =>
      new Response(JSON.stringify({ providers }), { status: 200 });
    if (init?.method === "DELETE") return list(rows.slice(0, 1));
    loads += 1;
    if (loads > 1) return list(rows.slice(0, 1));
    await new Promise<void>((resolve) => (releaseOld = resolve));
    return list(rows);
  };
  const host = document.body.appendChild(document.createElement("div"));
  const second = createRoot(host);
  try {
    // A second list on the page starts the load that will be old.
    await act(async () => second.render(<ProviderSetupList />));
    assert.equal(loads, 1);
    await view.click("Remove Goose");
    await act(async () => {
      releaseOld();
      for (let i = 0; i < 10; i++) await new Promise((resolve) => setImmediate(resolve));
    });
    assert.equal(loads, 2, "the old answer is dropped and the list loads again");
    assert.equal(host.querySelector('[aria-label="Remove Goose"]') === null, true);
    assert.throws(() => view.button("Remove Goose"));
  } finally {
    await act(async () => second.unmount());
    host.remove();
    await view.unmount();
  }
});

void test("a failed registry search says so below the CLIs of this Mac", async () => {
  const kiro = row("kiro-cli", "Kiro");
  globalThis.fetch = async (input) =>
    String(input).includes("/registry")
      ? new Response("{}", { status: 500 })
      : new Response("{}", { status: 200 });
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  try {
    await act(async () =>
      root.render(
        <AddProviderWizard
          providers={[row("claude-code", "Claude"), kiro]}
          save={async () => {}}
          onDone={() => {}}
          onCancel={() => {}}
        />,
      ),
    );
    const input = host.querySelector("input")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        "kiro",
      );
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    assert.ok(host.querySelector('[role="status"]'), "the search shows a skeleton row");
    await act(async () => new Promise((resolve) => setTimeout(resolve, 600)));
    assert.match(host.textContent!, /Kiro/);
    assert.ok(host.querySelector('[role="alert"]'), "the failure shows with the local row");
    assert.equal(host.querySelector('[role="status"]') === null, true);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

void test("a slow registry search shows its progress, and a failed one teaches no time", async (t) => {
  const { expectedWait } = await import("@/shared/lib/wait-estimate");
  let now = 0;
  // Real timers: jsdom stops its own frame interval here, and a mocked clearInterval would leak it.
  t.mock.method(performance, "now", () => now);
  const held: Array<(response: Response) => void> = [];
  globalThis.fetch = () => new Promise<Response>((resolve) => held.push(resolve));
  const host = document.body.appendChild(document.createElement("div"));
  const progress = () => host.querySelectorAll('[role="progressbar"]').length;
  const root = createRoot(host);
  /** Search, let the answer take 3 seconds, and give it. */
  const search = async (query: string, response: Response) => {
    await act(async () => {
      const input = host.querySelector("input")!;
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        query,
      );
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      await new Promise((resolve) => setTimeout(resolve, 400));
    });
    assert.equal(progress(), 0, "a short wait shows no progress");
    await act(async () => {
      now += 3000;
      await new Promise((resolve) => setTimeout(resolve, 1100));
    });
    assert.equal(progress(), 1);
    await act(async () => {
      for (const answer of held.splice(0)) answer(response.clone());
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    assert.equal(progress(), 0);
  };
  try {
    await act(async () =>
      root.render(
        <AddProviderWizard
          providers={[row("claude-code", "Claude")]}
          save={async () => {}}
          onDone={() => {}}
          onCancel={() => {}}
        />,
      ),
    );
    await search("slow-a", new Response("{}", { status: 500 }));
    assert.equal(expectedWait("registry-search"), null, "a failed search");
    await search("slow-b", Response.json({ agents: [] }));
    assert.equal(expectedWait("registry-search"), 3000);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
