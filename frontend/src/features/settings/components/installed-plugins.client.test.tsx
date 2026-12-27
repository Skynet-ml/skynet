/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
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
/** The server's answers by method and path. A route that is not here answers 404. */
let answers: Record<string, unknown> = {};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://api.example.test");
  const method = init?.method ?? "GET";
  const path = url.pathname + url.search;
  calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null });
  const answer = answers[`${method} ${path}`];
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
const { AddMarketplaceDialog } = await import("./AddMarketplaceDialog");
const { InstalledPlugins } = await import("./InstalledPlugins");
const { directoryGroups, PluginDirectory } = await import("./PluginDirectory");
const { PluginLogo } = await import("./PluginLogo");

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

const forget = () => {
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
        plugin("notes", { enabled, servers: [{ name: "db", type: "stdio", address: null }] }),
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
