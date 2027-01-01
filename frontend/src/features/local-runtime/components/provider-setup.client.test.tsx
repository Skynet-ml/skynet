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
const { toast } = await import("react-toastify");
const { AddProviderDialog, AddProviderWizard, ProviderSetupList } = await import("./ProviderSetup");
const { act } = React;

after(() => dom.window.close());

/** What the fake backend answers about the files of a removed agent. */
let filesLeft = false;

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
    return new Response(JSON.stringify({ providers: rows, files_left: filesLeft }), { status: 200 });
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

void test("a removal that leaves the agent's files says so", async () => {
  const list = await mount();
  const said: string[] = [];
  const warning = toast.warning;
  toast.warning = ((text: string) => (said.push(text), 1)) as typeof toast.warning;
  filesLeft = true;
  try {
    await list.click("Remove Goose");
    await list.release(list.removals[0]!);
    assert.deepEqual(said, ["The provider was removed, but its files are still on this computer."]);
  } finally {
    filesLeft = false;
    toast.warning = warning;
    await list.unmount();
  }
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
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith("/login/status")) return new Response(JSON.stringify({ signed_in: true }));
      if (url.includes("/output")) {
        await new Promise((resolve) => setTimeout(resolve, 1100));
        return new Response(JSON.stringify({ ...(body as object), status: "done", data: "", offset: 0 }));
      }
      return new Response(JSON.stringify(body), { status });
    };
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    try {
      await act(async () => root.render(<HostLoginTerminal provider={cli} kind="install" />));
      await act(async () => host.querySelector("button")!.click());
      // The terminal reads its output only after it is on the page.
      for (const wait of [0, 100, 1400, 0])
        await act(() => new Promise((resolve) => setTimeout(resolve, wait)));
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
  };
  await install({ detail: "start_failed" }, 409);
  assert.equal(learned(), 0, "a refusal");
  await install({ kind: "install", status: "running", error: null }, 200);
  assert.equal(learned(), 1, "a finished install");
});

/** Mount one CLI's terminal and count the tabs that the app opens. */
async function runTerminal(options: {
  kind: "install" | "login";
  login?: Record<string, unknown>;
  loginStatus?: number;
  signedIn?: boolean;
  installed?: () => void;
}) {
  const { HostLoginTerminal } = await import("./HostLoginTerminal");
  const cli = { ...row("opencode", "OpenCode"), installed: false, install_command: "opencode-install" };
  const posts: string[] = [];
  const state = (kind: string, rest: Record<string, unknown>) => ({
    provider: "opencode",
    kind,
    status: "running",
    method: null,
    url: null,
    user_code: null,
    opens_page: true,
    exit_code: null,
    error: null,
    detail: null,
    ...rest,
  });
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (init?.method === "POST") posts.push(url.split("/opencode")[1] ?? url);
    if (url.includes("/output")) {
      // The server holds this answer until the sign-in changes.
      if (options.kind === "login" || posts.includes("/login")) return new Promise<Response>(() => {});
      const done = state("install", { status: "done", exit_code: 0, data: "installed", offset: 9 });
      return new Response(JSON.stringify(done));
    }
    if (url.endsWith("/login/status"))
      return new Response(JSON.stringify({ signed_in: options.signedIn ?? false, ready: false }));
    if (url.includes("/install"))
      return new Response(JSON.stringify(state("install", {})));
    if (options.loginStatus)
      return new Response(JSON.stringify({ detail: "start_failed" }), { status: options.loginStatus });
    return new Response(JSON.stringify(state("login", options.login ?? {})));
  };
  const opened: string[] = [];
  window.open = ((url: string) => (opened.push(url), null)) as typeof window.open;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  await act(async () =>
    root.render(<HostLoginTerminal provider={cli} kind={options.kind} onInstalled={options.installed} />),
  );
  await act(async () => host.querySelector("button")!.click());
  for (const wait of [0, 0, 0, 0, 900, 900])
    await act(() => new Promise((resolve) => setTimeout(resolve, wait)));
  return {
    host,
    opened,
    logins: () => posts.filter((each) => each === "/login").length,
    close: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

void test("a sign-in that starts after its view closed is stopped", async () => {
  const { HostLoginTerminal } = await import("./HostLoginTerminal");
  const cli = { ...row("opencode", "OpenCode"), installed: true };
  const sent: string[] = [];
  let answer: (response: Response) => void = () => {};
  globalThis.fetch = async (input, init) => {
    if (init?.method) sent.push(`${init.method} ${String(input).split("/opencode")[1]}`);
    if (String(input).endsWith("/login") && init?.method === "POST")
      return new Promise<Response>((resolve) => (answer = resolve));
    return Response.json({});
  };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  await act(async () => root.render(<HostLoginTerminal provider={cli} kind="login" />));
  await act(async () => host.querySelector("button")!.click());
  assert.deepEqual(sent, ["POST /login"]);
  await act(async () => root.unmount());
  host.remove();
  await act(async () => {
    answer(Response.json({ provider: "opencode", kind: "login", status: "running", error: null }));
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
  assert.deepEqual(sent, ["POST /login", "DELETE /login"]);
});

const PAGE = "https://example.test/device";

void test("the app opens no page for a CLI that opens it itself", async () => {
  const run = await runTerminal({ kind: "login", login: { url: PAGE, user_code: "ABCD-EFGH" } });
  try {
    assert.equal(run.logins(), 1);
    assert.deepEqual(run.opened, []);
  } finally {
    await run.close();
  }
});

void test("an agent's page opens only when the user presses its line, which names the address", async () => {
  const run = await runTerminal({ kind: "login", login: { url: PAGE, needs_consent: true } });
  try {
    assert.deepEqual(run.opened, []);
    const line = [...run.host.querySelectorAll("button")].find((b) => b.textContent?.includes("example.test"));
    assert.ok(line, "no line with the address");
  } finally {
    await run.close();
  }
});

void test("the app opens the page once for a CLI that did not open it, also with no code", async () => {
  for (const user_code of ["ABCD-EFGH", null]) {
    const run = await runTerminal({ kind: "login", login: { url: PAGE, user_code, opens_page: false } });
    try {
      assert.deepEqual(run.opened, [PAGE]);
    } finally {
      await run.close();
    }
  }
});

void test("a finished install goes on to the sign-in in the same terminal", async () => {
  let installed = 0;
  const run = await runTerminal({
    kind: "install",
    login: { url: PAGE, opens_page: false },
    installed: () => (installed += 1),
  });
  try {
    assert.equal(installed, 1);
    assert.equal(run.logins(), 1, "the sign-in starts with no click");
    assert.deepEqual(run.opened, [PAGE]);
    assert.ok(![...run.host.querySelectorAll("button")].some((b) => b.textContent === "Sign in"));
  } finally {
    await run.close();
  }
});

void test("an install of a CLI that is signed in starts no sign-in", async () => {
  const run = await runTerminal({ kind: "install", signedIn: true });
  try {
    assert.equal(run.logins(), 0);
  } finally {
    await run.close();
  }
});

void test("a refused sign-in after an install says so and does not loop", async () => {
  const run = await runTerminal({ kind: "install", loginStatus: 409 });
  try {
    assert.equal(run.logins(), 1);
    assert.ok(run.host.querySelector("button"), "a way to try again");
  } finally {
    await run.close();
  }
});

void test("a CLI of an engine in WSL says where to sign in and to install", async () => {
  const { HostLoginTerminal } = await import("./HostLoginTerminal");
  const { formatMsg } = await import("@/shared/lib/messages");
  const cli = { ...row("slow-cli", "Slow"), installed: false, install_command: "slow-install" };
  globalThis.fetch = async (input) =>
    String(input).endsWith("/login/status")
      ? new Response(JSON.stringify({ signed_in: null }))
      : new Response(JSON.stringify({ detail: "not_available" }), { status: 404 });
  for (const kind of ["login", "install"] as const) {
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    try {
      await act(async () => root.render(<HostLoginTerminal provider={cli} kind={kind} />));
      await act(async () => host.querySelector("button")!.click());
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
      assert.ok(
        host.textContent.includes(
          formatMsg("local_providers.login.error.not_available", { name: "Slow" }),
        ),
        kind,
      );
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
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
  let signingIn = false;
  globalThis.fetch = async (input) => {
    if (String(input).endsWith("/cli-usage/updates")) versionChecks += 1;
    const url = String(input);
    if (url.endsWith("/login/status")) return new Response(JSON.stringify({ signed_in: false }));
    if (url.includes("/output") && signingIn) return new Promise<Response>(() => {});
    if (url.endsWith("/login")) signingIn = true;
    if (url.includes("/install") || url.includes("/output") || url.endsWith("/login")) {
      return new Response(
        JSON.stringify({
          provider: "opencode",
          kind: signingIn ? "login" : "install",
          status: url.includes("/output") ? "done" : "running",
          method: "",
          url: null,
          user_code: null,
          opens_page: true,
          exit_code: null,
          error: null,
          data: "",
          offset: 0,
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
  globalThis.fetch = async (input) =>
    String(input).endsWith("/local/engine/status")
      ? Response.json({ state: "off" })
      : new Promise<Response>((resolve) => held.push(resolve));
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
      now += 6000;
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
    assert.equal(expectedWait("registry-search"), 6000);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

const RUNNING = { status: "running" };

/** Mount the add wizard on an installed Copilot whose sign-in answers `login` and whose check says `signedIn`. */
async function mountCopilot(
  login: Record<string, unknown>,
  signedIn: () => boolean | null,
  ready = false,
) {
  const copilot: HostCliProvider = { ...row("copilot", "Copilot"), installed: true, enabled: false };
  const calls: string[] = [];
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.includes("/login")) calls.push(`${init?.method ?? "GET"} ${url.split("/copilot")[1]}`);
    // The server holds this answer until the sign-in changes.
    if (url.includes("/login/output")) return new Promise<Response>(() => {});
    const body = url.endsWith("/login/status")
      ? { signed_in: signedIn(), ready }
      : url.includes("/login")
        ? {
            provider: "copilot",
            kind: "login",
            method: null,
            url: null,
            user_code: null,
            exit_code: null,
            error: null,
            ...login,
          }
        : {};
    return new Response(JSON.stringify(body), { status: 200 });
  };
  let changes = 0;
  const onChange = () => (changes += 1);
  window.addEventListener(PROVIDERS_CHANGED_EVENT, onChange);
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  await act(async () =>
    root.render(
      <AddProviderWizard
        providers={[copilot]}
        save={async () => {}}
        onDone={() => {}}
        onCancel={() => {}}
      />,
    ),
  );
  await act(async () => host.querySelector<HTMLButtonElement>('[role="radio"]')!.click());
  await act(async () => {
    const buttons = host.querySelectorAll("button");
    buttons[buttons.length - 1]!.click();
  });
  // An effect runs only when its `act` ends, so each answer needs its own turn.
  for (const wait of [0, 0, 0, 0, 900])
    await act(() => new Promise((resolve) => setTimeout(resolve, wait)));
  return {
    host,
    /** How many times the wizard started the sign-in. */
    starts: () => calls.filter((each) => each === "POST /login").length,
    calls,
    changes: () => changes,
    close: async () => {
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, onChange);
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

void test("a sign-in opens the terminal and offers no other way", async () => {
  const page = await mountCopilot(RUNNING, () => false);
  try {
    assert.equal(page.starts(), 1);
    assert.ok(!page.calls.some((each) => each.includes("/methods")));
    assert.equal(page.host.querySelector('select, [role="combobox"]'), null);
  } finally {
    await page.close();
  }
});

void test("a CLI that is already signed in starts no sign-in", async () => {
  const page = await mountCopilot(RUNNING, () => true);
  try {
    assert.equal(page.starts(), 0);
  } finally {
    await page.close();
  }
});

void test("a CLI that cannot tell but has models can be added, and starts no sign-in", async () => {
  const page = await mountCopilot(RUNNING, () => null, true);
  try {
    assert.equal(page.starts(), 0);
    const add = page.host.querySelector<HTMLButtonElement>(
      '[aria-label="Add provider"]',
    );
    assert.equal(add?.disabled, false);
  } finally {
    await page.close();
  }
});

void test("a finished sign-in tells the app that the providers changed", async () => {
  const page = await mountCopilot({ status: "done", exit_code: 0 }, () => null);
  try {
    assert.ok(page.changes() >= 1);
  } finally {
    await page.close();
  }
});

void test("the registry search asks the engine, and Skynet's own search answers when it fails", async () => {
  const { searchRegistryAgents } = await import("../hooks/use-host-cli-providers");
  const listed = ["alpha", "beta"].map((id) => ({
    id: `acp:${id}`,
    name: id,
    description: null,
    install_url: null,
    installed: false,
    added: false,
  }));
  let engineFails = false;
  const asked: string[] = [];
  globalThis.fetch = async (input, init) => {
    const { pathname, searchParams } = new URL(String(input));
    if (pathname === "/local/engine/status") return Response.json({ state: "ready" });
    if (pathname.endsWith("/providers/searchRegistry")) {
      asked.push(String(init?.body));
      if (engineFails) return Response.json({ detail: "failed" }, { status: 500 });
      return Response.json({ result: [{ id: "beta" }, { id: "hidden" }] });
    }
    const query = searchParams.get("query");
    return Response.json({ agents: query ? listed.slice(0, 1) : listed });
  };
  const ids = async () => (await searchRegistryAgents("a")).map(({ id }) => id);
  assert.deepEqual(await ids(), ["acp:beta"]);
  assert.deepEqual(JSON.parse(asked[0]!), { args: ["a"] });
  engineFails = true;
  assert.deepEqual(await ids(), ["acp:alpha"]);
});

type Phase = "idle" | "downloading" | "verifying" | "succeeded" | "failed" | "cancelled";

/** The sign-in step of Codex, which is not installed, on a fake engine. */
async function engineInstall({
  state = "ready",
  canInstall = true,
  signedIn = false,
}: { state?: string; canInstall?: boolean; signedIn?: boolean } = {}) {
  const { SignInStep } = await import("./ProviderSetup");
  const calls: Array<[string, unknown[]]> = [];
  const posts: string[] = [];
  const encoder = new TextEncoder();
  let watch: ReadableStreamDefaultController<Uint8Array> | undefined;
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  const working = { operation: "op-2", downloadedBytes: 0, totalBytes: null, message: null };
  let startAnswer: () => Response | Promise<Response> = () =>
    json({ result: { ...working, phase: "downloading" } });
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), "http://api.test").pathname;
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : {};
    if (path === "/local/engine/status") return json({ state, message: null });
    if (path.endsWith("/v1/providers/list"))
      return json({ result: [{ account: "codex", name: "Codex", installed: false, setup: { canInstall } }] });
    if (path.endsWith("/v1/providers/watchInstall")) {
      calls.push(["watchInstall", body.args]);
      return new Response(new ReadableStream<Uint8Array>({ start: (controller) => void (watch = controller) }));
    }
    if (path.includes("/v1/providers/")) {
      const name = path.split("/").at(-1)!;
      calls.push([name, body.args]);
      return name === "startInstall" ? startAnswer() : json({ result: null });
    }
    if (init?.method === "POST") posts.push(path);
    if (path.endsWith("/login/status")) return json({ signed_in: signedIn, ready: signedIn });
    if (path.endsWith("/output")) return new Promise<Response>(() => {});
    return json({ kind: "login", status: "running", error: null });
  };
  const events: string[] = [];
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const flush = () =>
    act(async () => {
      for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
    });
  const provider = { ...row("codex-cli", "Codex"), installed: false, install_command: "codex-install" };
  const render = (install: boolean) =>
    root.render(
      <SignInStep
        provider={provider}
        install={install}
        onInstalled={() => {
          events.push("installed");
          // The screen around the step reads the CLI list again.
          render(false);
        }}
        onReady={() => events.push("ready")}
      />,
    );
  await act(async () => render(true));
  await flush();
  return {
    host,
    calls,
    posts,
    events,
    flush,
    named: (name: string) => calls.filter(([method]) => method === name).map(([, args]) => args),
    onStart: (answer: () => Response | Promise<Response>) => (startAnswer = answer),
    started: () => json({ result: { ...working, phase: "downloading" } }),
    /** The connection ends; the page connects again by itself. */
    drop: async () => {
      await act(async () => watch!.close());
      await flush();
    },
    tell: async (phase: Phase, more: Record<string, unknown> = {}) => {
      await act(async () =>
        watch!.enqueue(
          encoder.encode(`${JSON.stringify({ type: "value", value: { ...working, phase, ...more } })}\n`),
        ),
      );
      await flush();
    },
    click: async (name: string) => {
      // The terminal asks with a whole sentence.
      const button = [...host.querySelectorAll("button")].find((b) =>
        b.textContent!.toLowerCase().includes(name.toLowerCase()),
      );
      assert.ok(button, `no "${name}" button`);
      await act(async () => button.click());
      await flush();
    },
    close: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

void test("the engine installs a CLI only after a press, shows the progress, and then the sign-in starts", async () => {
  const m = await engineInstall();
  try {
    assert.deepEqual(m.named("watchInstall"), [["codex"]]);
    // The engine keeps the result of an install from before.
    await m.tell("succeeded", { operation: "op-1" });
    assert.deepEqual(m.events, []);
    assert.deepEqual(m.named("startInstall"), []);
    assert.match(m.host.textContent!, /from OpenAI/);

    await m.click("Install Codex");
    assert.deepEqual(m.named("startInstall"), [["codex"]]);
    await m.tell("downloading", { downloadedBytes: 50, totalBytes: 200 });
    assert.match(m.host.textContent!, /25%/);
    await m.tell("verifying", { downloadedBytes: 200, totalBytes: 200 });
    assert.doesNotMatch(m.host.textContent!, /%/);
    await m.tell("succeeded");
    assert.deepEqual(m.events, ["installed"]);
    assert.deepEqual(m.posts.filter((path) => path.endsWith("/install")), []);
    assert.equal(m.posts.filter((path) => path.endsWith("/login")).length, 1);
  } finally {
    await m.close();
  }
});

void test("an engine install of a CLI that is signed in needs no sign-in", async () => {
  const m = await engineInstall({ signedIn: true });
  try {
    await m.click("Install Codex");
    await m.tell("succeeded");
    assert.deepEqual(m.events, ["installed", "ready"]);
    assert.deepEqual(m.posts, []);
  } finally {
    await m.close();
  }
});

void test("the end of an engine install that comes before the answer to its start counts once", async () => {
  const m = await engineInstall();
  try {
    let answer: () => void = () => {};
    m.onStart(() => new Promise((resolve) => (answer = () => resolve(m.started()))));
    await m.click("Install Codex");
    await m.tell("succeeded");
    await act(async () => answer());
    await m.flush();
    assert.deepEqual(m.events, ["installed"]);
  } finally {
    await m.close();
  }
});

void test("the user stops an engine install, and a failure says why", async () => {
  const m = await engineInstall();
  try {
    await m.click("Install Codex");
    await m.tell("downloading");
    await m.drop();
    assert.match(m.host.textContent!, /cannot read the state/);
    await act(() => new Promise((resolve) => setTimeout(resolve, 1500)));
    await m.tell("downloading");
    assert.doesNotMatch(m.host.textContent!, /cannot read the state/);
    await m.click("Cancel");
    assert.deepEqual(m.named("cancelInstall"), [["codex", "op-2"]]);
    await m.tell("cancelled");
    assert.match(m.host.textContent!, /You stopped the install/);
    await m.click("Install Codex");
    await m.tell("failed", { message: "The checksum is wrong." });
    assert.match(m.host.textContent!, /The checksum is wrong\./);
    m.onStart(() => new Response(JSON.stringify({ code: "refused", message: "raw text" }), { status: 409 }));
    await m.click("Install Codex");
    assert.doesNotMatch(m.host.textContent!, /raw text/);
    assert.ok(m.host.querySelector(".text-destructive"));
    assert.deepEqual(m.events, []);
  } finally {
    await m.close();
  }
});

for (const [name, options] of [
  ["is off", { state: "off" }],
  ["cannot install the CLI", { canInstall: false }],
] as const)
  void test(`the terminal installs when the engine ${name}`, async () => {
    const m = await engineInstall(options);
    try {
      assert.deepEqual(m.named("watchInstall"), []);
      await m.click("Install Codex");
      assert.equal(m.posts.filter((path) => path.endsWith("/install")).length, 1);
      assert.deepEqual(m.named("startInstall"), []);
    } finally {
      await m.close();
    }
  });
