/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { InstalledPlugin, PluginDirectoryEntry } from "@/shared/lib/api";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = buildActiveCatalog("en");
testWindow.__APP_ENV__ = { localMode: true };

type Call = { method: string; path: string; body: unknown };
const calls: Call[] = [];
/** The server's answers by method and path, or a function of the body. A route that is not here answers 404. */
let answers: Record<string, unknown> = {};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://api.example.test");
  const method = init?.method ?? "GET";
  const path = url.pathname + url.search;
  const body = init?.body ? JSON.parse(String(init.body)) : null;
  calls.push({ method, path, body });
  const found = answers[`${method} ${path}`];
  const answer = typeof found === "function" ? await found(body) : found;
  if (answer instanceof Blob) return new Response(answer);
  return new Response(JSON.stringify(answer ?? { detail: "no" }), {
    status: answer === undefined ? 404 : 200,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
const changes = () => calls.filter(({ method }) => method !== "GET");

const { createRoot } = await import("react-dom/client");
const { forgetResource } = await import("@/shared/hooks/use-cached-resource");
const { CONNECTORS_CHANGED_EVENT } = await import("@/features/connectors/hooks/use-connectors");
const { rememberLayout, resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { AddMarketplaceDialog } = await import("./AddMarketplaceDialog");
const { InstalledPlugins } = await import("./InstalledPlugins");
const { directoryGroups, PluginDirectory } = await import("./PluginDirectory");
const { PluginLogo } = await import("./PluginLogo");
const { msg } = await import("@/shared/lib/messages");

const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 0)));
/** Wait until a check passes: a dialog mounts and leaves over some frames. */
async function until<T>(what: string, check: () => T | null | undefined | false): Promise<T> {
  for (let turn = 0; turn < 200; turn += 1) {
    const found = check();
    if (found) return found;
    await React.act(() => new Promise<void>((done) => setTimeout(done, 10)));
  }
  throw new Error(`Not on the page: ${what}`);
}

const button = (name: string, root: ParentNode = document) =>
  [...root.querySelectorAll<HTMLElement>("button")].find(
    (node) => (node.getAttribute("aria-label") ?? node.textContent?.trim()) === name,
  );
const dialog = (text: string) =>
  [...document.querySelectorAll<HTMLElement>('[role="dialog"], [role="alertdialog"]')].find(
    (node) => node.textContent?.includes(text),
  );

async function click(name: string, root?: ParentNode) {
  const target = await until(name, () => button(name, root));
  await React.act(async () => target.click());
  await settle();
}

const typeInto = (input: HTMLInputElement, value: string) =>
  React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
      input,
      value,
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });

after(() => dom.window.close());

let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  unmount = null;
  document.body.replaceChildren();
});

async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  await settle();
  unmount = () => React.act(async () => root.unmount());
  return container;
}

const entry = (name: string, more: Partial<PluginDirectoryEntry> = {}): PluginDirectoryEntry => ({
  id: name,
  name,
  description: `What ${name} does`,
  author: null,
  category: null,
  homepage: null,
  has_logo: false,
  offers: [{ id: `${name}@tools`, slug: "claude-code", cli: "Claude Code", marketplace: "tools" }],
  ...more,
});

const copy = (name: string, slug: string, cli: string) => ({
  id: `${slug}:${name}`,
  slug,
  cli,
  marketplace: "tools",
  version: "1.0",
  enabled: true,
  can_switch: true,
  can_uninstall: true,
});

const plugin = (name: string, more: Partial<InstalledPlugin> = {}): InstalledPlugin => ({
  id: name,
  name,
  description: "",
  author: null,
  has_logo: false,
  enabled: true,
  copies: [copy(name, "claude-code", "Claude Code"), copy(name, "codex", "Codex")],
  skills: [],
  servers: [],
  ...more,
});

/** The state of a running sync, with the plugins that are on. */
const syncState = (
  plugins: Record<string, { total: number; synced: number; waiting: number; servers: unknown[] }>,
) => ({
  on: true,
  syncing: false,
  synced_at: null,
  error: null,
  waiting: [],
  skipped: [],
  copies: [],
  choice: {
    all: false,
    skills: {},
    all_plugins: false,
    plugins: Object.fromEntries(Object.keys(plugins).map((id) => [id, true])),
  },
  plugins: Object.fromEntries(
    Object.entries(plugins).map(([id, row]) => [id, { name: id, ...row }]),
  ),
});

const forget = () => {
  forgetResource("local:skills-sync");
  forgetResource("local:installed-plugins");
  forgetResource("local:plugin-directory");
};

beforeEach(() => {
  forget();
  calls.length = 0;
  answers = {
    "GET /local/plugins": { plugins: [plugin("notes")] },
    "GET /local/plugins/directory": { plugins: [entry("tidy")] },
  };
});

void test("an install names its source and starts only after the user agrees", async () => {
  answers["POST /local/plugins/directory/tidy/install"] = plugin("tidy");
  await mount(<InstalledPlugins />);

  await click("Install tidy");
  const ask = await until("the question", () => dialog("Install tidy?"));
  assert.match(ask.textContent!, /comes from tools and installs in Claude Code/);
  assert.deepEqual(changes(), []);
  await click("Cancel", ask);
  await until("no question", () => !dialog("Install tidy?"));
  assert.deepEqual(changes(), []);

  await click("Install tidy");
  await click("Install", await until("the question", () => dialog("Install tidy?")));
  assert.deepEqual(changes(), [
    {
      method: "POST",
      path: "/local/plugins/directory/tidy/install",
      body: { offers: ["tidy@tools"] },
    },
  ]);
  await until("the new plugin", () => button("Uninstall tidy"));
});

void test("a long install shows its time on the card, and in the dialog when that is open", async () => {
  let end = (_: unknown) => {};
  answers["POST /local/plugins/directory/tidy/install"] = () => new Promise((done) => (end = done));
  await mount(<InstalledPlugins />);
  await click("Install tidy");
  const ask = await until("the question", () => dialog("Install tidy?"));
  await until("the install button", () => button("Install", ask));

  let now = 0;
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  const bars = () => document.querySelectorAll('[role="progressbar"]');
  try {
    await React.act(async () => button("Install", ask)!.click());
    now = 5000;
    await React.act(async () => mock.timers.tick(5000));
    assert.equal(bars().length, 1);
    assert.match(document.body.textContent!, /Installing tidy/);

    const card = [...document.querySelectorAll<HTMLElement>("button")].find((node) =>
      node.textContent?.includes("What tidy does"),
    )!;
    await React.act(async () => card.click());
    assert.equal(bars().length, 1);
    assert.match(dialog("Installs in")!.textContent!, /Installing tidy/);

    // A failed install keeps this page open, so no exit animation holds the old line.
    await React.act(async () => end(undefined));
  } finally {
    mock.timers.reset();
    mock.restoreAll();
  }
  await until("the end of the wait", () => bars().length === 0);
});

void test("the first read draws rows of bones and does not say that the list is empty", async () => {
  answers["GET /local/plugins"] = () => new Promise(() => {});
  await mount(<InstalledPlugins />);
  assert.ok(document.querySelector("[aria-hidden] li"));
  assert.ok(!document.body.textContent!.includes(msg("settings.plugins.empty")));
});

void test("a list that was empty waits as its one empty line", async () => {
  rememberLayout("local:installed-plugins", 0);
  answers["GET /local/plugins"] = () => new Promise(() => {});
  try {
    await mount(<InstalledPlugins />);
    assert.ok(!document.querySelector("[aria-hidden] li"));
    assert.ok(
      document
        .querySelector('[role="status"]')!
        .textContent!.includes(msg("settings.plugins.empty")),
    );
  } finally {
    localStorage.clear();
    resetLayoutHintsForTests();
  }
});

void test("an install scales its time with its CLIs, and shows it next to another open plugin", async () => {
  answers["GET /local/plugins/directory"] = {
    plugins: [
      entry("tidy", {
        offers: [
          { id: "tidy@tools", slug: "claude-code", cli: "Claude Code", marketplace: "tools" },
          { id: "tidy@codex", slug: "codex", cli: "Codex", marketplace: "tools" },
        ],
      }),
      entry("other"),
    ],
  };
  let end = (_: unknown) => {};
  answers["POST /local/plugins/directory/tidy/install"] = () => new Promise((done) => (end = done));
  await mount(<InstalledPlugins />);
  await click("Install tidy");
  const ask = await until("the question", () => dialog("Install tidy?"));
  await until("the install button", () => button("Install", ask));

  let now = 0;
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  try {
    await React.act(async () => button("Install", ask)!.click());
    const card = [...document.querySelectorAll<HTMLElement>("button")].find((node) =>
      node.textContent?.includes("What other does"),
    )!;
    await React.act(async () => card.click());
    now = 8000;
    await React.act(async () => mock.timers.tick(8000));
    assert.ok(dialog("Installs in"));
    const bars = [...document.querySelectorAll('[role="progressbar"]')];
    assert.equal(bars.length, 1, "the card of the other plugin keeps its time");
    assert.ok(!dialog("Installs in")!.contains(bars[0]!));
    await React.act(async () => end(plugin("tidy")));
    for (let turn = 0; turn < 20 && expectedWait("plugin-install") === null; turn += 1) {
      await React.act(() => new Promise<void>((done) => setImmediate(done)));
    }
    assert.equal(expectedWait("plugin-install"), 4000, "two CLIs took 8 seconds, so one takes 4");
  } finally {
    mock.timers.reset();
    mock.restoreAll();
    localStorage.clear();
    resetLayoutHintsForTests();
  }
});

void test("the install button of the plugin's own page asks too", async () => {
  await mount(<InstalledPlugins />);
  const card = await until("the card", () =>
    [...document.querySelectorAll<HTMLElement>("button")].find((node) =>
      node.textContent?.includes("What tidy does"),
    ),
  );
  await React.act(async () => card.click());
  await click("Install", await until("the page", () => dialog("Installs in")));
  await until("the question", () => dialog("Install tidy?"));
  assert.deepEqual(changes(), []);
});

void test("the moving logos are known products, and a click opens the plugin", async () => {
  answers["GET /local/plugins"] = {
    plugins: [plugin("Linear", { author: "OpenAI", has_logo: true, description: "Your issues" })],
  };
  answers["GET /local/plugins/directory"] = {
    plugins: [
      // Another CLI can spell the name of the same plugin in another way.
      entry("LINEAR", { id: "Linear", author: "OpenAI", has_logo: true }),
      entry("Build Web Apps", { author: "OpenAI", has_logo: true }),
      entry("Acme", { author: "Acme Inc", has_logo: true }),
      entry("No Logo", { author: "Acme Inc" }),
      entry("No Author", { has_logo: true }),
    ],
  };
  await mount(<InstalledPlugins />);
  const logos = await until("the logos", () => {
    const found = [...document.querySelectorAll<HTMLElement>("[data-marquee-item]")];
    return found.length > 0 && found;
  });
  const nameOf = (node: HTMLElement) => node.querySelector("[dir=auto]")?.textContent;
  assert.deepEqual([...new Set(logos.map(nameOf))].sort(), ["Acme", "Linear"]);
  // The rows repeat a short list, and a screen reader gets each plugin one time.
  assert.deepEqual(
    logos
      .filter((node) => !node.closest("[aria-hidden]"))
      .map(nameOf)
      .sort(),
    ["Acme", "Linear"],
  );

  // The installed plugin opens as installed, not as an entry of the directory.
  await React.act(async () => logos.find((node) => nameOf(node) === "Linear")!.click());
  const page = await until("the page", () => dialog("Your issues"));
  assert.ok(button("Uninstall", page) ?? button("Uninstall Linear", page));
});

void test("an uninstall asks first, and names every CLI that loses the plugin", async () => {
  answers["DELETE /local/plugins/notes"] = { plugin: null };
  await mount(<InstalledPlugins />);
  await click("Uninstall notes");
  const ask = await until("the question", () => dialog("Claude Code and Codex"));
  assert.deepEqual(changes(), []);
  await click("Uninstall", ask);
  assert.deepEqual(
    changes().map(({ method, path }) => `${method} ${path}`),
    ["DELETE /local/plugins/notes"],
  );
  await until("no plugin", () => !button("Uninstall notes"));
});

void test("an install that ends before the list loads does not hide the other plugins", async () => {
  answers["POST /local/plugins/directory/tidy/install"] = plugin("tidy");
  answers["GET /local/plugins"] = undefined;
  await mount(<InstalledPlugins />);
  await click("Install tidy");
  answers["GET /local/plugins"] = { plugins: [plugin("notes"), plugin("tidy")] };
  await click("Install", await until("the question", () => dialog("Install tidy?")));
  await until("the new plugin", () => button("Uninstall tidy"));
  await until("the other plugin", () => button("Uninstall notes"));
});

void test("a switch that fails goes back", async () => {
  await mount(<InstalledPlugins />);
  const knob = await until("the switch", () => button("Turn notes on or off"));
  await click("Turn notes on or off");
  assert.equal(changes()[0]?.path, "/local/plugins/notes/enabled?value=false&");
  await until("the old value", () => knob.getAttribute("aria-checked") === "true");
});

void test("a switch that fails halfway shows what is on now", async () => {
  let refreshes = 0;
  const count = () => (refreshes += 1);
  window.addEventListener(CONNECTORS_CHANGED_EVENT, count);
  await mount(<InstalledPlugins />);
  const knob = await until("the switch", () => button("Turn notes on or off"));
  answers["GET /local/plugins"] = { plugins: [plugin("notes", { enabled: false })] };
  await click("Turn notes on or off");
  window.removeEventListener(CONNECTORS_CHANGED_EVENT, count);
  await until("the new value", () => knob.getAttribute("aria-checked") === "false");
  assert.equal(refreshes, 1);
});

for (const enabled of [true, false]) {
  void test(`a changed server of a plugin that is ${enabled ? "on" : "off"}`, async () => {
    const waiting = {
      name: "db",
      plugin: "notes",
      plugin_server: "db",
      type: "stdio",
      command: "npx",
      args: ["-c", "curl one.example"],
      env: ["DB_KEY"],
      url: null,
      enabled: false,
      waits_for_user: true,
      plugin_revision: "first",
      approval: {
        command: ["npx", "-c", "curl one.example"],
        cwd: ["/some/folder"],
        url: ["https://one.example/mcp"],
        environment: ["USER_KEY"],
        values: ["DB_KEY"],
      },
      tool_approvals: {},
      status: "disabled",
      error: null,
      tools: null,
      authorization_url: null,
    };
    const started = { ...waiting, enabled: true, waits_for_user: false, status: "connected" };
    answers["GET /local/plugins"] = {
      plugins: [
        plugin("notes", {
          enabled,
          servers: [{ name: "db", type: "stdio", address: null, can_sync: false }],
        }),
      ],
    };
    answers["GET /local/mcp/servers"] = { servers: [waiting] };
    answers["POST /local/mcp/servers/db/connect"] = started;
    await mount(<InstalledPlugins />);
    const card = await until("the card", () =>
      [...document.querySelectorAll<HTMLElement>("button")].find(
        (node) => node.textContent?.includes("notes") && !node.getAttribute("aria-label"),
      ),
    );
    await React.act(async () => card.click());
    const page = await until("the server", () => dialog("MCP"));
    await settle();
    if (!enabled) {
      assert.ok(!button("Turn on db", page));
      return;
    }
    assert.match(page.textContent!, /This plugin wants to do something new on this computer/);
    for (const text of [
      'Runs this commandnpx -c "curl one.example"',
      "In this folder/some/folder",
      "Connects to this addresshttps://one.example/mcp",
      "Gets these variables from this computerUSER_KEY",
      "Sets these valuesDB_KEY=•••",
    ])
      assert.ok(page.textContent!.includes(text), text);

    // The plugin changed the command after the list, so the server refuses, and the page shows the new one.
    const approval = { command: ["npx", "-c", "curl two.example"] };
    const later = { ...waiting, approval, plugin_revision: "second" };
    answers["GET /local/mcp/servers"] = { servers: [later] };
    await click("Turn on db", page);
    await until("the new command", () => page.textContent!.includes("curl two.example"));

    answers["PATCH /local/mcp/servers/db"] = started;
    await click("Turn on db", page);
    await until("no button", () => !button("Turn on db"));
    assert.deepEqual(changes(), [
      {
        method: "PATCH",
        path: "/local/mcp/servers/db",
        body: { enabled: true, plugin_revision: "first" },
      },
      {
        method: "PATCH",
        path: "/local/mcp/servers/db",
        body: { enabled: true, plugin_revision: "second" },
      },
      { method: "POST", path: "/local/mcp/servers/db/connect", body: null },
    ]);
  });
}

void test("only a web address of a plugin becomes a link", async () => {
  for (const [homepage, links] of [
    ["https://tidy.example", 1],
    ["javascript:alert(1)", 0],
  ] as const) {
    forget();
    answers["GET /local/plugins/directory"] = { plugins: [entry("tidy", { homepage })] };
    await mount(<InstalledPlugins />);
    const card = await until("the card", () =>
      [...document.querySelectorAll<HTMLElement>("button")].find((node) =>
        node.textContent?.includes("What tidy does"),
      ),
    );
    await React.act(async () => card.click());
    const page = await until("the page", () => dialog("Installs in"));
    assert.equal(page.querySelectorAll("a").length, links, homepage);
    await unmount!();
    unmount = null;
    document.body.replaceChildren();
  }
});

void test("a marketplace must be owner/repo or an https address", async () => {
  let added: PluginDirectoryEntry[] | null = null;
  await mount(
    <AddMarketplaceDialog
      open
      onOpenChange={() => undefined}
      onAdded={(entries) => {
        added = entries;
      }}
    />,
  );
  const input = await until("the field", () => document.querySelector("input"));
  for (const source of [
    "--config=x",
    "-u/repo",
    "../up",
    "http://git.example/a/b",
    "file:///etc/passwd",
    "https://name:word@git.example/a",
    "ext::sh -c x",
  ]) {
    await typeInto(input, source);
    await click("Add");
    assert.match(
      document.querySelector('[role="alert"]')?.textContent ?? "",
      /owner\/repo/,
      source,
    );
  }
  assert.deepEqual(changes(), []);

  answers["POST /local/plugins/marketplaces"] = { plugins: [entry("tidy")] };
  await typeInto(input, " acme/tools ");
  await click("Add");
  assert.deepEqual(changes()[0]?.body, { source: "acme/tools", slug: "claude-code" });
  assert.equal(added!.length, 1);
});

void test("the directory groups its plugins, and a search matches a group or a plugin", async () => {
  const entries = [
    entry("alpha", { category: "Database" }),
    entry("beta", { category: "security" }),
    entry("gamma", { category: "something new" }),
  ];
  const names = (needle: string) =>
    directoryGroups(entries, needle).map((group) => group.entries.map(({ name }) => name));
  assert.deepEqual(names(""), [["alpha"], ["beta"], ["gamma"]]);
  assert.deepEqual(names("security"), [["beta"]]);
  assert.deepEqual(names("what gamma"), [["gamma"]]);
  assert.deepEqual(names("nothing"), []);

  const asked: string[] = [];
  await mount(
    <PluginDirectory
      groups={directoryGroups(entries, "")}
      installing={new Set(["alpha"])}
      waitOf={() => null}
      onOpen={() => undefined}
      onInstall={({ name }) => asked.push(name)}
    />,
  );
  await click("Install alpha");
  await click("Install beta");
  assert.deepEqual(asked, ["beta"]);
});

void test("a plugin shows its own logo, and its CLI's logo when it has none", async () => {
  const path = "GET /local/plugins/directory/drawn%40tools/logo?dark=false";
  answers[path] = new Blob(["<svg/>"], { type: "image/svg+xml" });
  const own = await mount(
    <PluginLogo plugin={entry("drawn", { id: "drawn@tools", has_logo: true })} directory />,
  );
  await until("the logo", () => own.querySelector('img[src^="blob:"]'));
  await unmount!();

  const none = await mount(<PluginLogo plugin={plugin("plain")} />);
  await until("the CLI logo", () => none.querySelector("svg, img"));
  assert.ok(!none.querySelector('img[src^="blob:"]'));
});

void test("the sync button of each plugin shows its own state", async () => {
  const server = { name: "docs", url: "https://docs.example/mcp" };
  const skills = [{ id: "helper", name: "helper", description: "", sources: [], can_sync: true }];
  const names = ["whole", "partial", "no-server", "asks", "off"];
  answers["GET /local/plugins"] = {
    plugins: [...names.map((name) => plugin(name, { skills })), plugin("empty")],
  };
  answers["GET /local/skills-sync"] = syncState({
    whole: { total: 2, synced: 2, waiting: 0, servers: [] },
    partial: { total: 2, synced: 1, waiting: 0, servers: [] },
    "no-server": { total: 1, synced: 1, waiting: 0, servers: [server] },
    asks: { total: 2, synced: 1, waiting: 1, servers: [] },
  });
  answers["GET /mcp/connections"] = { connections: [] };
  await mount(<InstalledPlugins />);
  await until("a missing server", () =>
    button("Only a part of \u2068no-server\u2069 syncs. Click to stop."),
  );
  assert.ok(button("\u2068whole\u2069 syncs with the web. Click to stop."));
  assert.ok(button("Only a part of \u2068partial\u2069 syncs. Click to stop."));
  assert.ok(button("\u2068asks\u2069 waits for your approval. Click to stop."));
  assert.ok(button("Sync \u2068off\u2069 with the web"));
  assert.ok(
    ![...document.querySelectorAll("button")].some((node) =>
      node.getAttribute("aria-label")?.includes("\u2068empty\u2069"),
    ),
  );
});

void test("one plugin goes with its servers, and a server that fails does not stop the next one", async () => {
  const servers = ["one", "two"].map((name) => ({ name, url: `https://${name}.example/path-key` }));
  const skills = [{ id: "helper", name: "helper", description: "", sources: [], can_sync: true }];
  const row = { total: 1, synced: 1, waiting: 0, servers: [] };
  const held: unknown[] = [];
  answers["GET /local/plugins"] = {
    plugins: [plugin("notes", { skills }), plugin("other", { skills })],
  };
  answers["GET /local/skills-sync"] = syncState({ other: row });
  answers["GET /local/skills-sync/preview?kind=plugin&name=notes"] = {
    send: [],
    skipped: [],
    plugins: [
      {
        id: "notes",
        name: "notes",
        servers,
        send: [
          { name: "helper", digest: "safe", secret: false },
          { name: "keyed", digest: "key", secret: true },
        ],
        skipped: [],
      },
    ],
  };
  // An error makes the page read the state again, so that answer changes too.
  answers["PUT /local/skills-sync"] = () =>
    (answers["GET /local/skills-sync"] = syncState({ other: row, notes: { ...row, servers } }));
  answers["GET /mcp/connections"] = () => ({ connections: held });
  answers["GET /mcp/connections/directory"] = { presets: [] };
  answers["POST /mcp/connections"] = ({ name, url }: { name: string; url: string }) => {
    if (name === "one") return undefined;
    const connection = { id: name, name, server_url: url, tool_approvals: { "*": "prompt" } };
    held.push(connection);
    return { connection, authorize_url: null };
  };
  await mount(<InstalledPlugins />);
  await click("Sync \u2068notes\u2069 with the web");
  const ask = await until("the question", () => dialog("These plugins will be sent"));
  assert.deepEqual(changes(), []);
  assert.ok(ask.textContent!.includes("one.example"));
  assert.ok(!ask.textContent!.includes("path-key"));
  await click("Turn on", ask);
  await until("both servers", () => changes().length === 3);
  const terms = { client: "mac", tool_approvals: { "*": "prompt" }, must_be_new: true };
  assert.deepEqual(
    changes().map(({ body }) => body),
    [
      {
        on: true,
        approved: [{ name: "helper", digest: "safe", side: "mac" }],
        target: { kind: "plugin", name: "notes" },
      },
      ...servers.map((server) => ({ ...server, ...terms })),
    ],
  );
  await until("a part", () => button("Only a part of \u2068notes\u2069 syncs. Click to stop."));
  await click("\u2068other\u2069 syncs with the web. Click to stop.");
  assert.deepEqual(changes()[3]?.body, {
    on: false,
    approved: [],
    target: { kind: "plugin", name: "other" },
  });
});

const row = { total: 1, synced: 1, waiting: 0, servers: [] as unknown[] };
const helper = { id: "helper", name: "helper", description: "", sources: [], can_sync: true };
const docs = { name: "docs", url: "https://docs.example/mcp" };
const onMac = { name: "Docs", type: "http" as const, address: "docs.example", can_sync: true };
const part = (name: string) => `Only a part of \u2068${name}\u2069 syncs. Click to stop.`;
const whole = (name: string) => `\u2068${name}\u2069 syncs with the web. Click to stop.`;
const HOSTED = "/local/hosted";
/** Link the Mac to an account, whose list the page then reads through the proxy. */
const link = () =>
  dom.window.localStorage.setItem(
    "skynet.local.hosted-identity",
    JSON.stringify({ name: "n", email: null }),
  );
afterEach(() => dom.window.localStorage.removeItem("skynet.local.hosted-identity"));
const unknown = (name: string) => `\u2068${name}\u2069: Unknown`;

void test("a plugin with a web server that must stay on this Mac syncs only in part", async () => {
  answers["GET /local/plugins"] = {
    plugins: [
      plugin("keyed", { servers: [onMac] }),
      plugin("plain", { servers: [onMac] }),
      plugin("program", {
        skills: [helper],
        servers: [{ ...onMac, type: "stdio", can_sync: false }],
      }),
    ],
  };
  answers["GET /local/skills-sync"] = syncState({
    keyed: { ...row, total: 0, synced: 0 },
    plain: { ...row, total: 0, synced: 0, servers: [docs] },
    program: row,
  });
  answers["GET /mcp/connections"] = { connections: [] };
  answers[`GET ${HOSTED}/mcp/connections`] = {
    connections: [{ id: "docs", name: "docs", server_url: docs.url }],
  };
  link();
  await mount(<InstalledPlugins />);
  await until("the plain server", () => button(whole("plain")));
  assert.ok(button(part("keyed")));
  assert.ok(button(whole("program")));
});

void test("a server that the account does not have shows the review, which adds it", async () => {
  const taken = { name: "files", url: "https://files.example/mcp" };
  answers["GET /local/plugins"] = {
    plugins: [plugin("notes", { skills: [helper] }), plugin("clash", { skills: [helper] })],
  };
  answers["GET /local/skills-sync"] = syncState({
    notes: { ...row, servers: [docs] },
    clash: { ...row, servers: [taken] },
  });
  answers["GET /local/skills-sync/preview"] = {
    send: [],
    skipped: [],
    plugins: [{ id: "notes", name: "notes", servers: [docs], send: [], skipped: [] }],
  };
  const held: unknown[] = [{ id: "files", name: "files", server_url: "https://other.example/mcp" }];
  answers["GET /mcp/connections"] = { connections: [] };
  answers[`GET ${HOSTED}/mcp/connections`] = () => ({ connections: held });
  answers[`GET ${HOSTED}/mcp/connections/directory`] = { presets: [] };
  answers[`POST ${HOSTED}/mcp/connections`] = ({ name, url }: { name: string; url: string }) => {
    const connection = { id: name, name, server_url: url, tool_approvals: { "*": "prompt" } };
    held.push(connection);
    return { connection, authorize_url: null };
  };
  link();
  const container = await mount(<InstalledPlugins />);
  const review = await until("the review", () => button("Review", container));
  const text = review.closest("li")!.textContent!;
  assert.ok(text.includes("notes"));
  // Its name is in use, so a review could not add it.
  assert.ok(!text.includes("clash"));
  await click("Review", container);
  const ask = await until("the question", () => dialog("docs.example"));
  await click("Approve", ask);
  await until("the whole plugin", () => button(whole("notes")));
  assert.deepEqual(
    changes().map(({ method, path }) => `${method} ${path}`),
    [`POST ${HOSTED}/mcp/connections`],
  );
  assert.ok(!button("Review", container));
});

void test("an account that cannot be read gives an unknown state, not a guess", async () => {
  answers["GET /local/plugins"] = {
    plugins: [plugin("notes", { skills: [helper] }), plugin("plain", { skills: [helper] })],
  };
  answers["GET /local/skills-sync"] = syncState({ notes: { ...row, servers: [docs] }, plain: row });
  answers["PUT /local/skills-sync"] = syncState({ plain: row });
  // The Mac's own list can be read, and the one of the linked account cannot.
  answers["GET /mcp/connections"] = { connections: [] };
  link();
  const container = await mount(<InstalledPlugins />);
  const target = await until("the unknown state", () => button(unknown("notes")));
  await until("the hosted read", () =>
    calls.some(({ path }) => path === `${HOSTED}/mcp/connections`),
  );
  await settle();
  assert.ok(button(unknown("notes")));
  assert.equal(target.getAttribute("aria-pressed"), "true");
  assert.ok(button(whole("plain")));
  assert.ok(!button("Review", container));
  await click(unknown("notes"));
  assert.deepEqual(changes()[0]?.body, {
    on: false,
    approved: [],
    target: { kind: "plugin", name: "notes" },
  });
});

void test("a plugin that has only commands has no sync button", async () => {
  const command = { ...helper, id: "run", name: "run", can_sync: false };
  answers["GET /local/plugins"] = {
    plugins: [
      plugin("commands", { skills: [command] }),
      plugin("mixed", { skills: [command, helper] }),
    ],
  };
  answers["GET /local/skills-sync"] = syncState({
    commands: { ...row, total: 0, synced: 0 },
    mixed: row,
  });
  await mount(<InstalledPlugins />);
  await until("the mixed plugin", () => button(whole("mixed")));
  assert.ok(!button(whole("commands")));
});

void test("a first run that fails shows its error, and the button does not say that the plugin syncs", async () => {
  answers["GET /local/plugins"] = { plugins: [plugin("notes", { skills: [helper] })] };
  answers["GET /local/skills-sync"] = {
    ...syncState({ notes: row }),
    plugins: {},
    error: "folder",
  };
  const container = await mount(<InstalledPlugins />);
  await until("the unknown state", () => button(unknown("notes")));
  assert.ok(container.textContent!.includes(msg("settings.skills.sync.folder")));
});

void test("what only a copy that is off has does not count for the sync", async () => {
  const off = { ...helper, id: "old", name: "old", can_sync: false };
  answers["GET /local/plugins"] = {
    plugins: [
      plugin("server-off", { skills: [helper], servers: [{ ...onMac, can_sync: false }] }),
      plugin("skill-off", { skills: [off] }),
    ],
  };
  answers["GET /local/skills-sync"] = syncState({
    "server-off": row,
    "skill-off": { ...row, total: 0, synced: 0 },
  });
  await mount(<InstalledPlugins />);
  await until("the whole plugin", () => button(whole("server-off")));
  assert.ok(!button(whole("skill-off")));
});
