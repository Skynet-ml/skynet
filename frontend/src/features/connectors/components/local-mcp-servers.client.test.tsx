/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { LocalMcpServer } from "@/shared/lib/api";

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
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = {
  ...buildActiveCatalog("en"),
  "local_engine.mcp.failed": "{cli} could not start it",
  "local_engine.mcp.sign_in": "{cli} must sign in",
  "local_engine.mcp.no_tools": "Muse and Pi get none",
};

function server(over: Partial<LocalMcpServer> = {}): LocalMcpServer {
  return {
    name: "files",
    type: "stdio",
    command: "npx",
    args: ["-y", "@acme/files-mcp"],
    env: ["FILES_TOKEN"],
    url: null,
    enabled: true,
    tool_approvals: {},
    status: "connected",
    error: null,
    tools: ["read_file", "write_file"],
    authorization_url: null,
    ...over,
  };
}

interface Call {
  method: string;
  path: string;
  body: unknown;
}

// Each test sets the server answers; every request is kept in `calls`.
let calls: Call[] = [];
// The list also asks the chat engine, which is off unless a test says so.
let engineCalls: Call[] = [];
let servers: LocalMcpServer[] = [];
// `wait` holds the answer back, to test what happens while a request is in flight.
let extra: (
  call: Call,
) => { status?: number; body: unknown; wait?: Promise<unknown> } | undefined = () => undefined;

globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://api.example.test");
  const call: Call = {
    method: init?.method ?? "GET",
    path: url.pathname,
    body: typeof init?.body === "string" ? JSON.parse(init.body) : null,
  };
  const engine = call.path.startsWith("/local/engine/v1/mcp/");
  (engine ? engineCalls : calls).push(call);
  const reply = (body: unknown, status = 200) =>
    new Response(status === 204 ? null : JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  const custom = extra(call);
  if (custom?.wait) await custom.wait;
  if (custom) return reply(custom.body, custom.status);
  if (engine) return reply({ code: "disconnected", reason: "off" }, 503);
  if (call.method === "GET" && call.path === "/local/mcp/servers") return reply({ servers });
  // No server has a logo, unless a test says so.
  if (call.path.startsWith("/local/mcp/") && call.path.endsWith("/icon"))
    return reply({ icon: null });
  // This Mac has no linked account, so the account part of the list is empty.
  if (call.path.endsWith("/mcp/connections/directory")) return reply({ presets: [] });
  if (call.path.endsWith("/mcp/connections")) return reply({ connections: [] });
  if (call.path.endsWith("/connectors")) return reply({ connectors: [] });
  throw new Error(`unexpected request ${call.method} ${call.path}`);
}) as typeof fetch;

let toastErrors: string[] = [];
const { toast } = await import("react-toastify");
toast.error = ((content: unknown) => {
  toastErrors.push(String(content));
  return "";
}) as typeof toast.error;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { McpConnectionsList } = await import("./McpConnectionsList");
const { RETRY_DELAYS_MS, SIGN_IN_POLL_MS } = await import("./LocalMcpServers");

after(() => dom.window.close());

let unmount: (() => void) | null = null;
afterEach(() => {
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
  calls = [];
  engineCalls = [];
  servers = [];
  toastErrors = [];
  extra = () => undefined;
  delete testWindow.__APP_ENV__;
});

const flush = () => new Promise((done) => setTimeout(done, 0));

async function mount({ local = true } = {}) {
  if (local) testWindow.__APP_ENV__ = { localMode: true };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <McpConnectionsList />
      </TooltipProvider>,
    );
  });
  await React.act(flush);
  unmount = () => React.act(() => root.unmount());
  return container;
}

function byLabel(label: string): HTMLElement {
  const el = document.querySelector<HTMLElement>(`[aria-label="${label}"]`);
  assert.ok(el, `no element labelled ${label}`);
  return el;
}

function buttonByText(text: string, scope: ParentNode = document): HTMLElement {
  const el = [...scope.querySelectorAll<HTMLElement>("button")].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === text,
  );
  assert.ok(el, `no button ${text}`);
  return el;
}

function radio(group: HTMLElement, text: string): HTMLElement {
  const el = [...group.querySelectorAll<HTMLElement>('[role="radio"]')].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === text,
  );
  assert.ok(el, `no option ${text}`);
  return el;
}

async function click(el: HTMLElement) {
  await React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
  await React.act(flush);
}

async function type(el: HTMLElement, value: string) {
  const proto =
    el instanceof dom.window.HTMLTextAreaElement
      ? dom.window.HTMLTextAreaElement.prototype
      : dom.window.HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value")!.set!;
  await React.act(async () => {
    setter.call(el, value);
    el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

function field(id: string): HTMLElement {
  const el = document.getElementById(id);
  assert.ok(el, `no field ${id}`);
  return el;
}

// antd's Modal module starts a timer of this length at each click.
const MODAL_CLICK_MS = 100;

/** Run `body` with each retry timer firing at once; return the delays it asked for. */
async function withFastTimers(body: () => Promise<void>): Promise<number[]> {
  const delays: number[] = [];
  const realSetTimeout = globalThis.setTimeout;
  globalThis.setTimeout = ((fn: () => void, ms?: number) => {
    // A spinner's own clock is not a retry, and its 5 s equals a retry delay.
    if (new Error().stack?.includes("use-visible-for")) return realSetTimeout(fn, ms);
    if (ms && ms !== MODAL_CLICK_MS) delays.push(ms);
    return realSetTimeout(fn, 0);
  }) as typeof setTimeout;
  try {
    await body();
  } finally {
    globalThis.setTimeout = realSetTimeout;
  }
  return delays;
}

async function settle() {
  for (let i = 0; i < 20; i++) await React.act(flush);
}

function deferred() {
  let resolve: () => void = () => {};
  const promise = new Promise<void>((done) => (resolve = done));
  return { promise, resolve };
}

const NOTES: Partial<LocalMcpServer> = {
  name: "notes",
  type: "http",
  command: null,
  args: [],
  env: [],
  url: "https://notes.example.com/mcp",
};
const AUTH_URL = "https://auth.example.com/authorize";

function row(name: string): HTMLElement {
  const el = document.querySelector<HTMLElement>(`[data-local-mcp-server="${name}"]`);
  assert.ok(el, `no row ${name}`);
  return el;
}

void test("the web app asks for no local server", async () => {
  await mount({ local: false });
  assert.ok(!calls.some((c) => c.path.startsWith("/local/mcp/")));
});

void test("the list shows each server with its status, command or URL, and error", async () => {
  servers = [
    server(),
    server({
      name: "notes",
      type: "http",
      command: null,
      args: [],
      env: [],
      url: "https://notes.example.com/mcp",
      status: "needs_auth",
      tools: null,
    }),
    server({ name: "broken", status: "failed", error: "mcp_connection.exchange_failed" }),
    server({ name: "off", enabled: false, status: "disabled" }),
    server({ name: "odd", args: ["/my files", "/a\u202eb", "--api-key", "fake-secret"] }),
  ];
  await mount();
  assert.ok(row("odd").textContent?.includes('npx "/my files" "/a\\u{202e}b" --api-key •••'));
  assert.doesNotMatch(document.body.innerHTML, /fake-secret/);
  assert.match(row("files").textContent ?? "", /Connected/);
  assert.match(row("files").textContent ?? "", /npx -y @acme\/files-mcp/);
  assert.match(row("notes").textContent ?? "", /Needs sign-in/);
  assert.match(row("notes").textContent ?? "", /notes\.example\.com/);
  assert.match(row("broken").textContent ?? "", /Failed/);
  assert.match(row("broken").textContent ?? "", /did not complete the sign-in/);
  assert.match(row("off").textContent ?? "", /Off/);
  // Reconnect is offered only to rows that are on and not connected; sign out only to URL servers.
  assert.ok(!row("files").querySelector('[aria-label="Reconnect files"]'));
  assert.ok(row("notes").querySelector('[aria-label="Reconnect notes"]'));
  assert.ok(row("broken").querySelector('[aria-label="Reconnect broken"]'));
  assert.ok(!row("off").querySelector('[aria-label="Reconnect off"]'));
  assert.ok(row("notes").querySelector('[aria-label="Sign out of notes"]'));
  assert.ok(!row("files").querySelector('[aria-label="Sign out of files"]'));
});

void test("each row shows the logo of its server, or the MCP logo", async () => {
  const icon = "data:image/png;base64,iVBORw0KGgo=";
  servers = [server({ name: "with-logo" }), server({ name: "without-logo" })];
  extra = (call) =>
    call.path === "/local/mcp/servers/with-logo/icon" ? { body: { icon } } : undefined;
  await mount();
  await settle();
  assert.equal(row("with-logo").querySelector("img")?.getAttribute("src"), icon);
  assert.equal(row("without-logo").querySelector("img"), null);
  assert.ok(row("without-logo").querySelector('span[aria-hidden="true"] > svg'));
});

void test("add a stdio server sends the command, arguments and variable names, then connects", async () => {
  const added = server({ status: null, tools: null });
  extra = (call) => {
    if (call.method === "POST" && call.path === "/local/mcp/servers")
      return { status: 201, body: added };
    if (call.method === "POST" && call.path === "/local/mcp/servers/files/connect")
      return { body: server() };
    return undefined;
  };
  await mount();
  await click(buttonByText("Add a server"));
  await click(radio(byLabel("Server type"), "Command"));
  await type(field("local-mcp-name"), "files");
  await type(field("local-mcp-command"), "npx");
  await type(field("local-mcp-args"), "-y\n@acme/files-mcp\n");
  await type(field("local-mcp-env"), "FILES_TOKEN\n");
  await click(buttonByText("Add"));
  assert.deepEqual(
    calls.filter((c) => c.method === "POST").map((c) => [c.path, c.body]),
    [
      [
        "/local/mcp/servers",
        {
          name: "files",
          type: "stdio",
          command: "npx",
          args: ["-y", "@acme/files-mcp"],
          env: ["FILES_TOKEN"],
        },
      ],
      ["/local/mcp/servers/files/connect", null],
    ],
  );
  assert.match(row("files").textContent ?? "", /Connected/);
  assert.ok(!document.getElementById("local-mcp-name"));
});

void test("the command of a server comes from this computer, which starts it", async () => {
  const asked: string[] = [];
  const desktop = dom.window as unknown as { skynetDesktop?: unknown };
  desktop.skynetDesktop = {
    pickPath: async (kind: string, reader: string) => (asked.push(`${kind} for ${reader}`), "C:\\tools\\mcp.exe"),
  };
  try {
    await mount();
    await click(buttonByText("Add a server"));
    await click(radio(byLabel("Server type"), "Command"));
    await click(document.querySelector<HTMLElement>('button[aria-label="Choose file…"]')!);
    assert.deepEqual(asked, ["file for computer"]);
    assert.equal((field("local-mcp-command") as HTMLInputElement).value, "C:\\tools\\mcp.exe");
  } finally {
    delete desktop.skynetDesktop;
  }
});

void test("the add form takes only variable names, never a value", async () => {
  await mount();
  await click(buttonByText("Add a server"));
  await click(radio(byLabel("Server type"), "Command"));
  await type(field("local-mcp-name"), "files");
  await type(field("local-mcp-command"), "npx");
  await type(field("local-mcp-env"), "FILES_TOKEN=secret-value");
  await click(buttonByText("Add"));
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  assert.match(document.body.textContent ?? "", /Use names only/);
  assert.ok(!document.querySelector('input[type="password"]'));
});

void test("the add form refuses a name that a server on this Mac already uses", async () => {
  servers = [server()];
  await mount();
  await click(buttonByText("Add a server"));
  await click(radio(byLabel("Server type"), "Command"));
  await type(field("local-mcp-name"), "files");
  await type(field("local-mcp-command"), "npx");
  await click(buttonByText("Add"));
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  assert.match(document.body.textContent ?? "", /already uses this name/);
});

void test("a sign-in is read every few seconds, not with the retry backoff", async () => {
  const waiting = server({
    ...NOTES,
    status: "needs_auth",
    tools: null,
    authorization_url: AUTH_URL,
  });
  servers = [waiting];
  let reads = 0;
  extra = (call) => {
    if (call.method !== "GET" || call.path !== "/local/mcp/servers") return undefined;
    reads += 1;
    // The load and two polls see the sign-in; the third poll sees it end.
    return reads <= 3 ? undefined : { body: { servers: [server({ ...NOTES })] } };
  };
  const delays = await withFastTimers(async () => {
    await mount();
    await settle();
  });
  assert.deepEqual(delays, [SIGN_IN_POLL_MS, SIGN_IN_POLL_MS, SIGN_IN_POLL_MS]);
  assert.match(row("notes").textContent ?? "", /Connected/);
});

void test("a connect on one row keeps the spinner of another row", async () => {
  const a = server({ name: "alpha", status: "failed", error: "mcp_connection.declined" });
  const b = server({ name: "beta", status: "failed", error: "mcp_connection.declined" });
  servers = [a, b];
  const held = deferred();
  extra = (call) => {
    if (call.path === "/local/mcp/servers/alpha/connect") return { body: a, wait: held.promise };
    if (call.path === "/local/mcp/servers/beta/connect") return { body: b };
    return undefined;
  };
  await mount();
  await click(byLabel("Reconnect alpha"));
  await click(byLabel("Reconnect beta"));
  await settle();
  assert.ok(byLabel("Reconnect alpha").hasAttribute("disabled"));
  assert.ok(!byLabel("Reconnect beta").hasAttribute("disabled"));
  held.resolve();
  await settle();
  assert.ok(!byLabel("Reconnect alpha").hasAttribute("disabled"));
});

void test("add a URL server sends only the name and the URL", async () => {
  const added = server({
    name: "notes",
    type: "http",
    command: null,
    args: [],
    env: [],
    url: "http://localhost:3000/mcp",
    status: null,
    tools: null,
  });
  extra = (call) => {
    if (call.method === "POST" && call.path === "/local/mcp/servers")
      return { status: 201, body: added };
    if (call.method === "POST" && call.path === "/local/mcp/servers/notes/connect")
      return { body: { ...added, status: "connected", tools: [] } };
    return undefined;
  };
  await mount();
  await click(buttonByText("Add a server"));
  await type(field("mcp-custom-name"), "notes");
  await type(field("mcp-custom-url"), "ftp://notes");
  await click(buttonByText("Connect"));
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  // The backend refuses any "@" before the host, also an empty user name.
  await type(field("mcp-custom-url"), "http://@localhost:3000/mcp");
  await click(buttonByText("Connect"));
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  // The backend needs "//" before the host.
  await type(field("mcp-custom-url"), "http:localhost:3000/mcp");
  await click(buttonByText("Connect"));
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  await type(field("mcp-custom-url"), "http://localhost:3000/mcp");
  await click(buttonByText("Connect"));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, {
    name: "notes",
    type: "http",
    url: "http://localhost:3000/mcp",
  });
  assert.match(row("notes").textContent ?? "", /Connected/);
});

void test("connect starts the sign-in, then reads the list until the sign-in ends", async () => {
  const signIn = server({
    name: "notes",
    type: "http",
    command: null,
    args: [],
    env: [],
    url: "https://notes.example.com/mcp",
    status: "needs_auth",
    tools: null,
  });
  servers = [signIn];
  extra = (call) =>
    call.method === "POST" && call.path === "/local/mcp/servers/notes/connect"
      ? { body: { ...signIn, authorization_url: "https://auth.example.com/authorize" } }
      : undefined;
  const delays = await withFastTimers(async () => {
    await mount();
    servers = [{ ...signIn, status: "connected", tools: ["search"] }];
    await click(byLabel("Reconnect notes"));
    await React.act(flush);
    await React.act(flush);
  });
  assert.equal(calls.filter((c) => c.path === "/local/mcp/servers/notes/connect").length, 1);
  assert.equal(delays[0], RETRY_DELAYS_MS[0]);
  assert.match(row("notes").textContent ?? "", /Connected/);
});

void test("a server that does not answer retries with backoff, then stops", async () => {
  servers = [server({ status: "failed", error: "mcp_connection.tools_unavailable" })];
  extra = (call) =>
    call.method === "POST" && call.path === "/local/mcp/servers/files/connect"
      ? { body: server({ status: "failed", error: "mcp_connection.tools_unavailable" }) }
      : undefined;
  const delays = await withFastTimers(async () => {
    await mount();
    await click(byLabel("Reconnect files"));
    await settle();
  });
  assert.deepEqual(delays, [...RETRY_DELAYS_MS]);
  assert.equal(
    calls.filter((c) => c.path === "/local/mcp/servers/files/connect").length,
    1 + RETRY_DELAYS_MS.length,
  );
});

void test("a failed sign-in is not retried, so the browser does not open again", async () => {
  servers = [server({ ...NOTES, status: "failed", error: "mcp_connection.declined" })];
  extra = (call) =>
    call.method === "POST" && call.path === "/local/mcp/servers/notes/connect"
      ? { body: server({ ...NOTES, status: "failed", error: "mcp_connection.declined" }) }
      : undefined;
  const delays = await withFastTimers(async () => {
    await mount();
    await click(byLabel("Reconnect notes"));
    await settle();
  });
  assert.deepEqual(delays, []);
  assert.equal(calls.filter((c) => c.path === "/local/mcp/servers/notes/connect").length, 1);
});

void test("after a sign-in ends, a failure is not retried", async () => {
  servers = [server({ ...NOTES, status: "needs_auth", tools: null })];
  extra = (call) =>
    call.method === "POST" && call.path === "/local/mcp/servers/notes/connect"
      ? {
          body: server({
            ...NOTES,
            status: "needs_auth",
            tools: null,
            authorization_url: AUTH_URL,
          }),
        }
      : undefined;
  const delays = await withFastTimers(async () => {
    await mount();
    servers = [server({ ...NOTES, status: "failed", error: "mcp_connection.tools_unavailable" })];
    await click(byLabel("Reconnect notes"));
    await settle();
  });
  assert.deepEqual(delays, [RETRY_DELAYS_MS[0]]);
  assert.equal(calls.filter((c) => c.path === "/local/mcp/servers/notes/connect").length, 1);
  assert.match(row("notes").textContent ?? "", /Failed/);
});

void test("a request in flight at unmount starts no new timer", async () => {
  servers = [server({ ...NOTES, status: "needs_auth", tools: null, authorization_url: AUTH_URL })];
  const held = deferred();
  let reads = 0;
  extra = (call) => {
    if (call.method !== "GET" || call.path !== "/local/mcp/servers") return undefined;
    reads += 1;
    // The first read loads the list; the second is the poll, held until after unmount.
    return reads === 2 ? { body: { servers }, wait: held.promise } : undefined;
  };
  const delays = await withFastTimers(async () => {
    await mount();
    await settle();
    assert.equal(reads, 2);
    unmount?.();
    unmount = null;
    held.resolve();
    await settle();
  });
  assert.deepEqual(delays, [RETRY_DELAYS_MS[0]]);
  assert.equal(reads, 2);
});

void test("a retry in flight when the row is removed does not bring the row back", async () => {
  const failed = server({ status: "failed", error: "mcp_connection.tools_unavailable" });
  servers = [failed];
  const held = deferred();
  let connects = 0;
  extra = (call) => {
    if (call.method === "DELETE") return { status: 204, body: null };
    if (call.method !== "POST" || call.path !== "/local/mcp/servers/files/connect")
      return undefined;
    connects += 1;
    // The first connect is the click; the second is the retry, held until after the remove.
    return connects === 2 ? { body: failed, wait: held.promise } : { body: failed };
  };
  const delays = await withFastTimers(async () => {
    await mount();
    await click(byLabel("Reconnect files"));
    await settle();
    assert.equal(connects, 2);
    await click(byLabel("Remove files"));
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    assert.ok(dialog);
    await click(buttonByText("Remove", dialog));
    held.resolve();
    await settle();
  });
  assert.deepEqual(delays, [RETRY_DELAYS_MS[0]]);
  assert.equal(connects, 2);
  assert.ok(!document.querySelector('[data-local-mcp-server="files"]'));
});

void test("a sign-in poll changes only its own row", async () => {
  const waiting = server({
    ...NOTES,
    status: "needs_auth",
    tools: null,
    authorization_url: AUTH_URL,
  });
  servers = [waiting, server()];
  const held = deferred();
  let reads = 0;
  extra = (call) => {
    if (call.method === "DELETE") return { status: 204, body: null };
    if (call.method !== "GET" || call.path !== "/local/mcp/servers") return undefined;
    reads += 1;
    // The second read is the poll; it answers with the old list after "files" is removed.
    return reads === 2
      ? { body: { servers: [server({ ...NOTES }), server()] }, wait: held.promise }
      : undefined;
  };
  await withFastTimers(async () => {
    await mount();
    await settle();
    assert.equal(reads, 2);
    await click(byLabel("Remove files"));
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    assert.ok(dialog);
    await click(buttonByText("Remove", dialog));
    held.resolve();
    await settle();
  });
  assert.ok(!document.querySelector('[data-local-mcp-server="files"]'));
  assert.match(row("notes").textContent ?? "", /Connected/);
});

void test("a sign-in that runs at mount is followed until it ends", async () => {
  servers = [server({ ...NOTES, status: "needs_auth", tools: null, authorization_url: AUTH_URL })];
  let reads = 0;
  extra = (call) => {
    if (call.method !== "GET" || call.path !== "/local/mcp/servers") return undefined;
    reads += 1;
    return reads === 1 ? undefined : { body: { servers: [server({ ...NOTES })] } };
  };
  const delays = await withFastTimers(async () => {
    await mount();
    await settle();
  });
  assert.deepEqual(delays, [RETRY_DELAYS_MS[0]]);
  assert.match(row("notes").textContent ?? "", /Connected/);
});

void test("the switch turns the server on, then connects it", async () => {
  servers = [server({ enabled: false, status: "disabled", tools: null })];
  extra = (call) => {
    if (call.method === "PATCH") return { body: server({ status: null, tools: null }) };
    if (call.method === "POST" && call.path === "/local/mcp/servers/files/connect")
      return { body: server() };
    return undefined;
  };
  await mount();
  await click(byLabel("Use files in runs"));
  await settle();
  assert.deepEqual(
    calls.filter((c) => c.method !== "GET").map((c) => [c.method, c.path, c.body]),
    [
      ["PATCH", "/local/mcp/servers/files", { enabled: true }],
      ["POST", "/local/mcp/servers/files/connect", null],
    ],
  );
  assert.match(row("files").textContent ?? "", /Connected/);
});

void test("the tool modes stay locked while one change saves", async () => {
  servers = [server()];
  const held = deferred();
  extra = (call) =>
    call.method === "PATCH"
      ? { body: server({ tool_approvals: { write_file: "approve" } }), wait: held.promise }
      : undefined;
  await mount();
  await click(byLabel("Tools of files"));
  await click(radio(byLabel("How runs call write_file"), "Approve"));
  assert.equal(byLabel("How runs call read_file").getAttribute("aria-disabled"), "true");
  await click(radio(byLabel("How runs call read_file"), "Auto"));
  assert.equal(calls.filter((c) => c.method === "PATCH").length, 1);
  held.resolve();
  await settle();
  assert.ok(!byLabel("How runs call read_file").hasAttribute("aria-disabled"));
  await click(radio(byLabel("How runs call read_file"), "Auto"));
  assert.deepEqual(calls.filter((c) => c.method === "PATCH")[1]?.body, {
    tool_approvals: { write_file: "approve", read_file: "auto" },
  });
});

void test("focus stays on the selected mode while an arrow key change saves", async () => {
  servers = [server()];
  const held = deferred();
  extra = (call) =>
    call.method === "PATCH"
      ? { body: server({ tool_approvals: { write_file: "approve" } }), wait: held.promise }
      : undefined;
  await mount();
  await click(byLabel("Tools of files"));
  const ask = radio(byLabel("How runs call write_file"), "Ask");
  ask.focus();
  await React.act(async () => {
    ask.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }),
    );
  });
  await React.act(flush);
  const approve = radio(byLabel("How runs call write_file"), "Approve");
  assert.equal(byLabel("How runs call write_file").getAttribute("aria-disabled"), "true");
  assert.equal(approve.getAttribute("aria-checked"), "true");
  assert.equal(document.activeElement, approve);
  assert.ok(!approve.hasAttribute("disabled"));
  await React.act(async () => {
    approve.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }),
    );
  });
  await React.act(flush);
  assert.equal(document.activeElement, approve);
  assert.equal(calls.filter((c) => c.method === "PATCH").length, 1);
  held.resolve();
  await settle();
  assert.equal(document.activeElement, approve);
  await React.act(async () => {
    approve.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }),
    );
  });
  await React.act(flush);
  assert.equal(document.activeElement, radio(byLabel("How runs call write_file"), "Ask"));
  assert.equal(calls.filter((c) => c.method === "PATCH").length, 2);
});

void test("the switch turns the server off with PATCH", async () => {
  servers = [server()];
  extra = (call) =>
    call.method === "PATCH" ? { body: server({ enabled: false, status: "disabled" }) } : undefined;
  await mount();
  const toggle = byLabel("Use files in runs");
  assert.equal(toggle.getAttribute("aria-checked"), "true");
  await click(toggle);
  const patch = calls.find((c) => c.method === "PATCH");
  assert.equal(patch?.path, "/local/mcp/servers/files");
  assert.deepEqual(patch?.body, { enabled: false });
  assert.equal(byLabel("Use files in runs").getAttribute("aria-checked"), "false");
  assert.match(row("files").textContent ?? "", /Off/);
});

for (const status of ["error", "needs_auth"] as const) {
  void test(`the switch also turns off a server with the status ${status}`, async () => {
    servers = [server({ status, tools: null })];
    extra = (call) =>
      call.method === "PATCH"
        ? { body: server({ enabled: false, status: "disabled" }) }
        : undefined;
    await mount();
    assert.equal(byLabel("Use files in runs").getAttribute("aria-checked"), "true");
    await click(byLabel("Use files in runs"));
    assert.deepEqual(
      calls.filter((c) => c.method === "PATCH").map((c) => c.body),
      [{ enabled: false }],
    );
    assert.equal(byLabel("Use files in runs").getAttribute("aria-checked"), "false");
  });
}

void test("a tool mode change sends the whole approval map and keeps the tools", async () => {
  servers = [server({ tool_approvals: { read_file: "auto" } })];
  extra = (call) => {
    if (call.method !== "PATCH") return undefined;
    // The backend forgets the probe after an edit.
    return {
      body: server({
        tool_approvals: { read_file: "auto", write_file: "approve" },
        status: null,
        tools: null,
      }),
    };
  };
  await mount();
  await click(byLabel("Tools of files"));
  assert.equal(
    radio(byLabel("How runs call read_file"), "Auto").getAttribute("aria-checked"),
    "true",
  );
  assert.equal(
    radio(byLabel("How runs call write_file"), "Ask").getAttribute("aria-checked"),
    "true",
  );
  await click(radio(byLabel("How runs call write_file"), "Approve"));
  assert.deepEqual(calls.find((c) => c.method === "PATCH")?.body, {
    tool_approvals: { read_file: "auto", write_file: "approve" },
  });
  assert.equal(
    radio(byLabel("How runs call write_file"), "Approve").getAttribute("aria-checked"),
    "true",
  );
  assert.match(row("files").textContent ?? "", /Connected/);
});

void test("a click on a tool's current mode sends no PATCH", async () => {
  servers = [server({ tool_approvals: { read_file: "auto" } })];
  await mount();
  await click(byLabel("Tools of files"));
  await click(radio(byLabel("How runs call read_file"), "Auto"));
  await click(radio(byLabel("How runs call write_file"), "Ask"));
  assert.equal(calls.filter((c) => c.method === "PATCH").length, 0);
});

void test("sign out deletes the tokens with POST logout", async () => {
  const notes = server({
    name: "notes",
    type: "http",
    command: null,
    args: [],
    env: [],
    url: "https://notes.example.com/mcp",
  });
  servers = [notes];
  extra = (call) =>
    call.method === "POST" && call.path === "/local/mcp/servers/notes/logout"
      ? { body: { ...notes, status: "needs_auth", tools: null } }
      : undefined;
  await mount();
  await click(byLabel("Sign out of notes"));
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/local/mcp/servers/notes/logout"));
  assert.match(row("notes").textContent ?? "", /Needs sign-in/);
});

void test("remove asks first, then deletes the row", async () => {
  servers = [server()];
  extra = (call) => (call.method === "DELETE" ? { status: 204, body: null } : undefined);
  await mount();
  await click(byLabel("Remove files"));
  assert.equal(calls.filter((c) => c.method === "DELETE").length, 0);
  const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  assert.ok(dialog);
  assert.match(dialog.textContent ?? "", /Remove files\?/);
  await click(buttonByText("Remove", dialog));
  assert.deepEqual(
    calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    ["/local/mcp/servers/files"],
  );
  assert.ok(!document.querySelector('[data-local-mcp-server="files"]'));
});

void test("a failed action shows its error", async () => {
  servers = [server()];
  extra = (call) =>
    call.method === "PATCH"
      ? { status: 500, body: { detail: { code: "internal_error", message: "x" } } }
      : undefined;
  await mount();
  await click(byLabel("Use files in runs"));
  assert.equal(toastErrors.length, 1);
  assert.equal(byLabel("Use files in runs").getAttribute("aria-checked"), "true");
});

const ENGINE = "/local/engine/v1/mcp";
const TARGET = { chatId: "chat", providerThreadId: "session", server: "notes" };

void test("a server that a CLI could not start shows it on its row, and nothing shows while the engine is off", async () => {
  servers = [
    server({ source: "Codex", cli_name: "my files" }),
    server({ name: "off", source: "Codex", enabled: false, status: "disabled" }),
    server({ name: "mine" }),
  ];
  await mount();
  assert.doesNotMatch(document.body.textContent ?? "", /could not start it|Muse and Pi/);
  unmount?.();
  extra = (call) =>
    call.path === `${ENGINE}/failures`
      ? {
          body: {
            result: ["my files", "off", "mine"].map((name) => ({
              account: "codex",
              driver: "codex",
              server: name,
              signIn: null,
            })),
          },
        }
      : undefined;
  await mount();
  assert.match(row("files").textContent ?? "", /Codex could not start it/);
  // It cannot sign in, so there is no button for it.
  assert.ok(!row("files").querySelector('[aria-label="Reconnect files"]'));
  assert.doesNotMatch(row("off").textContent ?? "", /could not start it/);
  assert.doesNotMatch(row("mine").textContent ?? "", /could not start it/);
  assert.match(document.body.textContent ?? "", /Muse and Pi get none/);
});

void test("the CLI's own sign-in opens the page once and ends when the browser finished", async () => {
  servers = [server({ ...NOTES, source: "Codex" })];
  let signedIn = false;
  let polls = 0;
  let url = AUTH_URL;
  extra = (call) => {
    if (call.path === `${ENGINE}/failures`) {
      const failure = { account: "codex", driver: "codex", server: "notes", signIn: TARGET };
      return { body: { result: signedIn ? [] : [failure] } };
    }
    if (call.path === `${ENGINE}/signIn`) return { body: { result: { url } } };
    if (call.path === `${ENGINE}/signInFinished`) {
      polls += 1;
      // One answer that does not come does not end the sign-in.
      if (polls === 1) return { status: 503, body: { code: "disconnected", message: "x", reason: "starting" } };
      signedIn = polls === 3;
      return { body: { result: signedIn } };
    }
    return undefined;
  };
  const opened: unknown[] = [];
  const realOpen = dom.window.open;
  dom.window.open = ((...args: unknown[]) => {
    opened.push(args[0]);
    return null;
  }) as typeof dom.window.open;
  try {
    await mount();
    assert.match(row("notes").textContent ?? "", /Codex must sign in/);
    url = "file:///etc/hosts";
    await click(byLabel("Reconnect notes"));
    assert.deepEqual(opened, []);
    assert.equal(toastErrors.length, 1);
    url = AUTH_URL;
    await withFastTimers(async () => {
      await click(byLabel("Reconnect notes"));
      await settle();
    });
  } finally {
    dom.window.open = realOpen;
  }
  assert.deepEqual(opened, [AUTH_URL]);
  assert.equal(polls, 3);
  assert.deepEqual(engineCalls.find((c) => c.path === `${ENGINE}/signIn`)?.body, { args: [TARGET] });
  assert.doesNotMatch(row("notes").textContent ?? "", /must sign in/);
});
