/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { EngineMcpServer } from "@/features/local-engine/types";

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
  IntersectionObserver: class {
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
// The menu and the select ask for these; jsdom has no pointer capture.
Object.assign(dom.window.Element.prototype, {
  scrollIntoView: () => {},
  hasPointerCapture: () => false,
  setPointerCapture: () => {},
  releasePointerCapture: () => {},
});
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
/** The new texts wait in a file of their own until the catalogs take them. */
function newTexts(): Record<string, string> {
  try {
    const file = new URL("../../../../../.engine-i18n/wave5-P6.json", import.meta.url);
    const texts = JSON.parse(readFileSync(file, "utf8")) as Record<string, { en: string }>;
    return Object.fromEntries(Object.entries(texts).map(([key, { en }]) => [key, en]));
  } catch {
    return {};
  }
}
testWindow.__APP_MESSAGES__ = { ...buildActiveCatalog("en"), ...newTexts() };
testWindow.__APP_ENV__ = { localMode: true };

let state = "ready";
let answer: (method: string, args: unknown[]) => { status?: number; body: unknown };
/** The other routes of the backend, by path. */
let routes: Record<string, unknown> = {};
let calls: Array<{ method: string; args: unknown[] }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  const reply = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  if (pathname === "/local/engine/status") return reply({ state, message: "" });
  if (!pathname.startsWith("/local/engine/v1/"))
    return pathname in routes ? reply(routes[pathname]) : reply({ detail: "no" }, 404);
  const method = pathname.replace("/local/engine/v1/", "");
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  // No organization sets rules on this computer.
  if (method === "managedPolicy/get") return reply({ result: null });
  calls.push({ method, args });
  const { body, status } = answer(method, args);
  return reply(body, status);
}) as typeof fetch;

let toasts: string[] = [];
const { toast } = await import("react-toastify");
toast.error = ((content: unknown) => {
  toasts.push(String(content));
  return "";
}) as typeof toast.error;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { SettingsModalProvider } = await import("@/features/settings");
const { ConnectorsTab } = await import("./ConnectorsTab");
const { EngineMcpServers } = await import("./EngineMcpServers");
const { AgentServerSwitch } = await import("./AgentServerSwitch");

after(() => dom.window.close());
let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  unmount = null;
  document.body.replaceChildren();
  dom.window.localStorage.clear();
  calls = [];
  toasts = [];
  routes = {};
  state = "ready";
  testWindow.__APP_ENV__ = { localMode: true };
});

const settle = (ms = 30) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<TooltipProvider>{node}</TooltipProvider>));
  await settle();
  unmount = () => React.act(async () => root.unmount());
  return container;
}
const named = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role=menuitem], [role=option]")].filter(
    (node) => (node.getAttribute("aria-label") ?? node.textContent?.trim()) === name,
  );
const press = async (name: string) => {
  const target = named(name)[0];
  assert.ok(target, name);
  await React.act(async () => target.click());
  await settle();
};
const key = async (target: HTMLElement, name: string) => {
  await React.act(async () => {
    target.focus();
    target.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: name, bubbles: true }));
  });
  await settle();
};

const isOn = (name: string) => named(name).map((node) => node.getAttribute("aria-checked"));
const server = (over: Partial<EngineMcpServer> = {}): EngineMcpServer => ({
  name: "notes",
  folder: "/code/shop",
  address: "https://notes.example.test/mcp",
  on: true,
  signIn: "none",
  canSignIn: false,
  ...over,
});

void test("the user switches off a server that an agent added", async () => {
  answer = (method) => ({
    body: {
      result:
        method === "mcp/setServer"
          ? [server({ on: false }), server({ folder: null })]
          : [server(), server({ folder: null })],
    },
  });
  const view = await mount(<EngineMcpServers />);
  assert.match(view.textContent!, /MCP servers for agents.*shop.*All projects/);
  assert.deepEqual(isOn("Let agents use notes"), ["true", "true"]);
  await press("Let agents use notes");
  assert.deepEqual(calls.at(-1), {
    method: "mcp/setServer",
    args: [{ name: "notes", folder: "/code/shop", on: false }],
  });
  assert.deepEqual(isOn("Let agents use notes"), ["false", "true"]);
  assert.match(view.textContent!, /Off/);
});

void test("the connectors page of the settings shows the servers and switches one off", async () => {
  routes = {
    "/connectors": { connectors: [] },
    "/mcp/connections": { connections: [] },
    "/mcp/connections/directory": { presets: [] },
    "/local/mcp/servers": { servers: [] },
  };
  answer = (method) =>
    method === "mcp/servers" || method === "mcp/setServer"
      ? { body: { result: [server({ on: method === "mcp/servers" })] } }
      : { status: 500, body: {} };
  const view = await mount(
    <SettingsModalProvider>
      <ConnectorsTab />
    </SettingsModalProvider>,
  );
  assert.match(view.textContent!, /MCP servers for agents.*notes/);
  await press("Let agents use notes");
  assert.deepEqual(
    calls.filter(({ method }) => method === "mcp/setServer"),
    [{ method: "mcp/setServer", args: [{ name: "notes", folder: "/code/shop", on: false }] }],
  );
  assert.deepEqual(isOn("Let agents use notes"), ["false"]);
});

void test("a switch that fails stays as it was and says so", async () => {
  answer = (method) =>
    method === "mcp/servers" ? { body: { result: [server()] } } : { status: 500, body: {} };
  await mount(<EngineMcpServers />);
  await press("Let agents use notes");
  assert.equal(toasts.length, 1);
  assert.deepEqual(isOn("Let agents use notes"), ["true"]);
});

void test("the user signs in with the pasted address, then signs out", async () => {
  let signIn: EngineMcpServer["signIn"] = "signed_out";
  let refuse = true;
  answer = (method) => {
    if (method === "mcp/startServerSignIn")
      return { body: { result: { url: "https://login.example.test/" } } };
    if (method === "mcp/finishServerSignIn") {
      if (refuse) return { status: 409, body: { code: "refused" } };
      signIn = "signed_in";
      return { body: { result: null } };
    }
    if (method === "mcp/signOutServer") signIn = "signed_out";
    return { body: { result: [server({ signIn, canSignIn: signIn === "signed_out" })] } };
  };
  const opened: unknown[] = [];
  dom.window.open = ((...args: unknown[]) => {
    opened.push(args[0]);
    return null;
  }) as typeof dom.window.open;
  const view = await mount(<EngineMcpServers />);
  await press("Connect notes");
  assert.deepEqual(opened, ["https://login.example.test/"]);
  const field = view.querySelector("input")!;
  const callbackUrl = "http://127.0.0.1:9/callback?code=test";
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
      field,
      callbackUrl,
    );
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await press("Finish sign-in");
  assert.match(view.querySelector('[role="alert"]')!.textContent!, /did not finish the sign-in/);
  refuse = false;
  await press("Finish sign-in");
  assert.deepEqual(calls.findLast(({ method }) => method === "mcp/finishServerSignIn")?.args, [
    { name: "notes", folder: "/code/shop", callbackUrl },
  ]);
  assert.equal(view.querySelector("input"), null);
  await press("Sign out of notes");
  assert.deepEqual(calls.findLast(({ method }) => method === "mcp/signOutServer")?.args, [
    { name: "notes", folder: "/code/shop" },
  ]);
  assert.ok(named("Connect notes")[0]);
});

void test("a server is removed only after the user confirms it", async () => {
  answer = (method) => ({
    body: { result: method === "mcp/removeServer" ? [] : [server()] },
  });
  const view = await mount(<EngineMcpServers />);
  await press("Remove notes");
  assert.equal(calls.filter(({ method }) => method === "mcp/removeServer").length, 0);
  const confirm = [...dom.window.document.querySelectorAll("button")].find(
    (button) => button.textContent?.trim() === "Remove",
  );
  await React.act(async () => {
    confirm!.click();
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
  assert.deepEqual(calls.findLast(({ method }) => method === "mcp/removeServer")?.args, [
    { name: "notes", folder: "/code/shop" },
  ]);
  assert.equal(named("Let agents use notes")[0], undefined);
  assert.equal(view.querySelector('[role="switch"]'), null);
});

void test("a sign-in page that is not a web address does not open", async () => {
  answer = (method) => ({
    body: {
      result:
        method === "mcp/servers"
          ? [server({ signIn: "signed_out", canSignIn: true })]
          : { url: "file:///etc/hosts" },
    },
  });
  const opened: unknown[] = [];
  dom.window.open = ((...args: unknown[]) => {
    opened.push(args[0]);
    return null;
  }) as typeof dom.window.open;
  await mount(<EngineMcpServers />);
  await press("Connect notes");
  assert.deepEqual(opened, []);
  assert.equal(toasts.length, 1);
});

void test("a failed list has a retry; an empty one offers to add; an old engine and the web show nothing", async () => {
  answer = () => ({ status: 500, body: {} });
  const view = await mount(<EngineMcpServers />);
  assert.match(view.textContent!, /did not load/);
  answer = () => ({ body: { result: [server()] } });
  await React.act(async () => view.querySelector("button")!.click());
  await settle();
  assert.match(view.textContent!, /notes/);
  await unmount?.();
  answer = () => ({ body: { result: [] } });
  await mount(<EngineMcpServers />);
  assert.ok(named("Add a server for agents")[0]);
  await unmount?.();
  answer = () => ({ status: 501, body: { code: "unsupported" } });
  assert.equal((await mount(<EngineMcpServers />)).textContent, "");
  await unmount?.();
  calls = [];
  testWindow.__APP_ENV__ = {};
  assert.equal((await mount(<EngineMcpServers />)).textContent, "");
  assert.deepEqual(calls, []);
});

const field = (label: string) => {
  const found = [...document.querySelectorAll("label")].find((node) => node.textContent === label);
  const node = found
    ? document.getElementById(found.htmlFor)
    : document.querySelector(`[aria-label="${label}"]`);
  assert.ok(node, label);
  return node as HTMLInputElement;
};
const type = async (label: string, value: string) => {
  const node = field(label);
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(node), "value")!.set!.call(node, value);
    node.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
};
const saved = () => calls.filter(({ method }) => method === "mcp/saveServer");
const SETUP = { kind: "command", command: "", args: [], address: "", values: [], client: null };

void test("the user adds a server, and an error of a field shows at that field", async () => {
  let reason: string | null = "name:taken";
  answer = (method) => {
    if (method !== "mcp/saveServer") return { body: { result: [] } };
    return reason
      ? { status: 400, body: { code: "invalid", reason } }
      : { body: { result: [server({ name: "files", folder: null })] } };
  };
  await mount(<EngineMcpServers />);
  await press("Add a server for agents");
  assert.ok((named("Add server")[0] as HTMLButtonElement).disabled);
  await type("Name", "files");
  await type("Command", "files-server");
  await type("Arguments, one per line", "--root\n/code dir");
  await press("Add a variable");
  await type("Name of value 1", "TOKEN");
  await type("Value 1", "test-value");
  await press("Value 1 is a secret");
  assert.equal(field("Value 1").type, "password");
  await press("Add server");
  assert.deepEqual(saved().at(-1)?.args, [
    {
      name: "files",
      folder: null,
      isNew: true,
      on: true,
      setup: {
        ...SETUP,
        command: "files-server",
        args: ["--root", "/code dir"],
        values: [{ name: "TOKEN", value: "test-value", secret: true }],
      },
    },
  ]);
  assert.equal(field("Name").getAttribute("aria-invalid"), "true");
  assert.match(document.body.textContent!, /already uses this name/);
  reason = "variable:name:0";
  await press("Add server");
  assert.equal(field("Name").getAttribute("aria-invalid"), null);
  assert.equal(field("Name of value 1").getAttribute("aria-invalid"), "true");
  reason = null;
  await press("Add server");
  assert.deepEqual(isOn("Let agents use files"), ["true"]);
  assert.equal(named("Add server")[0], undefined);
});

void test("an edit keeps a saved secret and the arguments that the user did not touch", async () => {
  const setup = {
    ...SETUP,
    command: "files-server",
    args: ["two\nlines", ""],
    values: [{ name: "TOKEN", value: "", secret: true, savedAs: "TOKEN" }],
  };
  answer = (method) => ({
    body: {
      result:
        method === "mcp/serverSetup"
          ? { ...setup, startsWithChat: false, canSetStart: true }
          : [server({ folder: null })],
    },
  });
  await mount(<EngineMcpServers />);
  await press("Edit notes");
  assert.deepEqual(calls.at(-1), {
    method: "mcp/serverSetup",
    args: [{ name: "notes", folder: null }],
  });
  assert.ok(field("Name").disabled);
  assert.equal(field("Value 1").placeholder, "Saved. Type to replace it.");
  assert.ok((named("Value 1 is a secret")[0] as HTMLButtonElement).disabled);
  await press("Save server");
  assert.deepEqual(saved().at(-1)?.args, [{ name: "notes", folder: null, isNew: false, setup }]);
  await press("Edit notes");
  await press("Start with each chat");
  await press("Save server");
  assert.deepEqual(saved().at(-1)?.args, [
    { name: "notes", folder: null, isNew: false, setup: { ...setup, startsWithChat: true } },
  ]);
});

void test("a new server can start with each chat", async () => {
  answer = () => ({ body: { result: [] } });
  await mount(<EngineMcpServers />);
  await press("Add a server for agents");
  await type("Name", "files");
  await type("Command", "files-server");
  await press("Start with each chat");
  await press("Add server");
  assert.deepEqual((saved().at(-1)?.args[0] as { setup: unknown }).setup, {
    ...SETUP,
    command: "files-server",
    startsWithChat: true,
  });
});

void test("a server shows the picture that the engine found, and the MCP logo without one", async () => {
  const icon = "data:image/png;base64,AAAA";
  answer = () => ({ body: { result: [server({ icon }), server({ folder: null })] } });
  const view = await mount(<EngineMcpServers />);
  assert.deepEqual(
    [...view.querySelectorAll("img")].map((image) => image.getAttribute("src")),
    [icon],
  );
});

void test("an address can have the user's own registration", async () => {
  answer = () => ({ body: { result: [] } });
  await mount(<EngineMcpServers />);
  await press("Add a server for agents");
  await type("Name", "docs");
  await press("URL");
  await type("Server URL", "https://docs.example.test/mcp");
  await press("My own");
  await type("Client ID", "skynet");
  await press("Add server");
  assert.deepEqual((saved().at(-1)?.args[0] as { setup: unknown }).setup, {
    ...SETUP,
    kind: "address",
    address: "https://docs.example.test/mcp",
    client: { id: "skynet", secret: "", secretSaved: false, issuer: "", tokenAddress: "" },
  });
});

void test("an import reads the CLIs only on a press, and saves only what the user confirms", async () => {
  const found = (name: string, over: object) => ({
    name,
    newName: name,
    state: "new",
    on: false,
    dropped: [],
    sources: [{ cli: "codex", file: "config", folder: null }],
    setup: { ...SETUP, command: "docs-server" },
    ...over,
  });
  answer = (method) => ({
    body: {
      result:
        method === "mcp/foundServers"
          ? [
              found("Docs", { newName: "docs", dropped: ["cwd"] }),
              found("old", { state: "added" }),
              found("odd", { state: "unsupported", setup: null }),
            ]
          : [],
    },
  });
  await mount(<EngineMcpServers />);
  assert.deepEqual(
    calls.map(({ method }) => method),
    ["mcp/servers"],
  );
  await press("Import from CLIs on this computer");
  assert.match(
    document.body.textContent!,
    /Docs.*Not imported: cwd.*old.*Already added.*odd.*cannot be added/,
  );
  assert.equal(named("Import old")[0], undefined);
  assert.equal(named("Import odd")[0], undefined);
  await press("Import Docs");
  assert.deepEqual(saved(), []);
  assert.equal(field("Name").value, "docs");
  await press("Add server");
  assert.deepEqual(saved().at(-1)?.args, [
    {
      name: "docs",
      folder: null,
      isNew: true,
      on: false,
      setup: { ...SETUP, command: "docs-server" },
    },
  ]);
  assert.equal(calls.filter(({ method }) => /SignIn/.test(method)).length, 0);
});

void test("a project turns a general server off for itself, and follows the general switch again", async () => {
  routes = {
    "/agent/conversations": [
      { id: "c1", title: "One", workspace: { repo_provider: "local", repo_path: "/code/shop" } },
    ],
  };
  const general = (on: boolean | null) =>
    server({ folder: null, ...(on === null ? {} : { folders: [{ folder: "/code/shop", on }] }) });
  answer = (method, args) => ({
    body: {
      result: [
        general(
          method === "mcp/setServerInFolder" ? (args[0] as { on: boolean | null }).on : false,
        ),
        server({ name: "own" }),
      ],
    },
  });
  await mount(<EngineMcpServers />);
  const menu = () => field("notes in this project");
  assert.equal(menu().textContent, "Off");
  assert.equal(document.querySelector('[aria-label="own in this project"]'), null);
  await key(menu(), "Enter");
  await key(named("Use the general setting")[0]!, "Enter");
  assert.deepEqual(calls.at(-1), {
    method: "mcp/setServerInFolder",
    args: [{ name: "notes", folder: "/code/shop", on: null }],
  });
  assert.equal(menu().textContent, "Use the general setting");
});

void test("one switch keeps the agents from a server, in the rows of both CLIs", async () => {
  let off = ["other"];
  answer = (method, args) => {
    if (method === "mcp/setAgentServer") off = args[1] ? ["other"] : ["other", String(args[0])];
    return { body: { result: off } };
  };
  await mount(
    <>
      <AgentServerSwitch name="notes" locked={false} />
      <AgentServerSwitch name="notes" locked={false} />
      <AgentServerSwitch name="other" locked />
    </>,
  );
  // The rows share one read.
  assert.deepEqual(
    calls.map(({ method }) => method),
    ["mcp/agentServersOff"],
  );
  assert.deepEqual(isOn("Let agents use other"), ["false"]);
  assert.ok((named("Let agents use other")[0] as HTMLButtonElement).disabled);
  await press("Let agents use notes");
  assert.deepEqual(calls.at(-1), { method: "mcp/setAgentServer", args: ["notes", false] });
  assert.deepEqual(isOn("Let agents use notes"), ["false", "false"]);
  await press("Let agents use notes");
  assert.deepEqual(isOn("Let agents use notes"), ["true", "true"]);
});

void test("the agents switch says when it did not load, and it hides while the engine is off", async () => {
  answer = () => ({ status: 500, body: {} });
  const view = await mount(<AgentServerSwitch name="notes" locked={false} />);
  assert.match(view.textContent!, /did not load/);
  await unmount?.();
  state = "off";
  assert.equal((await mount(<AgentServerSwitch name="notes" locked={false} />)).textContent, "");
});
