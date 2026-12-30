/*
 * node --test cannot load .tsx, so connectors-tab.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type {
  ConnectorStatus,
  LocalMcpServer,
  McpConnection,
  McpDirectoryEntry,
  McpToolApproval,
  finishMcpConnection,
} from "@/shared/lib/api";
import type { McpDesktopCallback } from "@/shared/lib/mcp-desktop-finish";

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
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  // The spotlight mask animates an SVG cut-out.
  SVGElement: dom.window.SVGElement,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
type TestWindow = {
  __APP_MESSAGES__: unknown;
  __APP_ENV__?: { localMode?: true; appUrlScheme?: string };
  skynetDesktop?: unknown;
};
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = buildActiveCatalog("en");

const LINEAR_ID = "11111111-1111-4111-8111-111111111111";
const GITHUB_ID = "22222222-2222-4222-8222-222222222222";
const SENTRY_ID = "22222222-2222-4222-8222-222222222222";

function connection(over: Partial<McpConnection> = {}): McpConnection {
  return {
    id: LINEAR_ID,
    name: "linear",
    title: "Linear",
    server_url: "https://mcp.linear.app/mcp",
    status: "connected",
    enabled: true,
    last_error: null,
    tool_approvals: {},
    ...over,
  };
}

interface Call {
  method: string;
  path: string;
  url: string;
  body: unknown;
  // True when the Mac sent the call to the linked hosted account; `path` drops the proxy prefix.
  hosted: boolean;
}

// Each test sets the server answers; every request is kept in `calls`.
let calls: Call[] = [];
let connections: McpConnection[] = [];
// The Mac's own rows; the web and the hosted account answer with `connections`.
let macConnections: McpConnection[] = [];
let presets: McpDirectoryEntry[] = [];
// The dataset links of `GET /connectors`; none is linked unless a test says so.
let links: ConnectorStatus[] = [];
// `wait` holds the answer back, to test what happens while a request is in flight.
let extra: (
  call: Call,
) => { status?: number; body: unknown; wait?: Promise<unknown> } | undefined = () => undefined;

globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://api.example.test");
  const method = init?.method ?? "GET";
  const hosted = url.pathname.startsWith("/local/hosted/");
  const call: Call = {
    method,
    path: hosted ? url.pathname.slice("/local/hosted".length) : url.pathname,
    url: url.toString(),
    body: typeof init?.body === "string" ? JSON.parse(init.body) : null,
    hosted,
  };
  // The chat engine is off here; local-mcp-servers.client.test.tsx covers it.
  if (call.path.startsWith("/local/engine/"))
    return new Response(JSON.stringify({ code: "disconnected", reason: "off" }), { status: 503 });
  calls.push(call);
  const reply = (body: unknown, status = 200) =>
    new Response(status === 204 ? null : JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  const custom = extra(call);
  if (custom?.wait) await custom.wait;
  if (custom) return reply(custom.body, custom.status);
  if (method === "GET" && call.path === "/mcp/connections")
    return reply({
      connections: !hosted && testWindow.__APP_ENV__?.localMode ? macConnections : connections,
    });
  if (method === "GET" && call.path === "/mcp/connections/directory") return reply({ presets });
  if (method === "GET" && call.path === "/connectors") return reply({ connectors: links });
  // No server has a logo, unless a test says so.
  if (call.path === "/local/mcp/icon") return reply({ icon: null });
  throw new Error(`unexpected request ${method} ${call.path}`);
}) as typeof fetch;

// window.open: the web flow opens a blank tab first, the Mac flow the sign-in URL.
interface Opened {
  args: unknown[];
  tab: { opener: unknown; location: { href: string }; closed: boolean; close: () => void };
  // The remembered OAuth return path when the tab opened; a new tab copies it.
  returnPath: string | null;
}
let opened: Opened[] = [];
// True when the browser blocks the new tab, so window.open gives null.
let blockPopup = false;
dom.window.open = ((...args: unknown[]) => {
  if (blockPopup) return null;
  const tab = {
    opener: dom.window as unknown,
    location: { href: String(args[0] ?? "") },
    closed: false,
    close() {
      tab.closed = true;
    },
  };
  opened.push({
    args,
    tab,
    returnPath: dom.window.sessionStorage.getItem("skynet.oauth-return.v1"),
  });
  return tab;
}) as unknown as typeof dom.window.open;

// The handle must never reach a log.
const logged: string[] = [];
for (const level of ["log", "info", "warn", "error", "debug"] as const) {
  const original = console[level].bind(console);
  console[level] = (...args: unknown[]) => {
    logged.push(
      args.map((a) => (a instanceof Error ? `${a.message} ${a.stack}` : String(a))).join(" "),
    );
    original(...args);
  };
}

// The error toasts, by text; no toast container is mounted.
let toastErrors: string[] = [];
const { toast } = await import("react-toastify");
toast.error = ((content: unknown) => {
  toastErrors.push(String(content));
  return "";
}) as typeof toast.error;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { McpConnectionsList } = await import("./McpConnectionsList");
const { startMcpDesktopFinish } = await import("@/shared/lib/mcp-desktop-finish");
const { mergeMacConnections } = await import("../hooks/use-connectors");
const { setClientLocale } = await import("@/shared/lib/runtime-locale");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");

after(() => dom.window.close());

let unmount: (() => void) | null = null;
// The window-wide Mac handler that a fake Mac starts, as the settings provider does.
let stopMac: (() => void) | null = null;
afterEach(() => {
  unmount?.();
  unmount = null;
  stopMac?.();
  stopMac = null;
  document.body.innerHTML = "";
  calls = [];
  opened = [];
  blockPopup = false;
  toastErrors = [];
  extra = () => undefined;
  presets = [];
  links = [];
  macConnections = [];
  delete testWindow.__APP_ENV__;
  delete testWindow.skynetDesktop;
  dom.window.localStorage.clear();
  dom.window.sessionStorage.clear();
  dom.reconfigure({ url: "https://example.test/" });
});

const flush = () => new Promise((done) => setTimeout(done, 0));

async function mount(focusProvider: string | null = null) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <McpConnectionsList focusProvider={focusProvider} />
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

function buttonByText(text: string): HTMLElement {
  const el = [...document.querySelectorAll<HTMLElement>("button")].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === text,
  );
  assert.ok(el, `no button ${text}`);
  return el;
}

async function click(el: HTMLElement) {
  await React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
  await React.act(flush);
}

async function type(el: HTMLElement, value: string) {
  const { HTMLInputElement, HTMLTextAreaElement } = dom.window;
  const field = el.tagName === "TEXTAREA" ? HTMLTextAreaElement : HTMLInputElement;
  const setter = Object.getOwnPropertyDescriptor(field.prototype, "value")!.set!;
  await React.act(async () => {
    setter.call(el, value);
    el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

function row(id: string): HTMLElement {
  const el = document.querySelector<HTMLElement>(`[data-mcp-connection="${id}"]`);
  assert.ok(el, `no row ${id}`);
  return el;
}

/**
 * Let a wait look 5 s longer, up to its next real tick. A mocked setInterval would
 * also catch the frame timer of jsdom, which then never stops, and the file hangs.
 */
async function skipFiveSeconds() {
  const realNow = performance.now.bind(performance);
  mock.method(performance, "now", () => realNow() + 5000);
  await React.act(() => new Promise((done) => setTimeout(done, 600)));
}

void test("each status shows its badge, the host and the last error", async () => {
  connections = [
    connection(),
    connection({
      id: "a",
      name: "a",
      title: "Needs",
      status: "needs_auth",
      last_error: "mcp_connection.reauth_required",
    }),
    connection({
      id: "b",
      name: "b",
      title: "Broken",
      status: "failed",
      server_url: "https://b.example.com/mcp",
      last_error: "mcp_connection.exchange_failed",
    }),
    connection({ id: "c", name: "c", title: "Off", enabled: false }),
    connection({ id: "d", name: "d", title: "Fresh", status: "pending" }),
  ];
  await mount();
  assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
  assert.match(row(LINEAR_ID).textContent ?? "", /mcp\.linear\.app/);
  assert.match(row("a").textContent ?? "", /Needs sign-in/);
  assert.doesNotMatch(row("a").textContent ?? "", /Sign in to the MCP server/);
  assert.match(row("b").textContent ?? "", /Failed/);
  assert.match(row("b").textContent ?? "", /b\.example\.com/);
  assert.match(row("b").textContent ?? "", /did not complete the sign-in/);
  assert.match(row("c").textContent ?? "", /Off/);
  assert.match(row("d").textContent ?? "", /Not connected/);
  // Reconnect is offered only to rows that are not connected.
  assert.ok(!row(LINEAR_ID).querySelector('[aria-label="Reconnect Linear"]'));
  assert.ok(row("b").querySelector('[aria-label="Reconnect Broken"]'));
});

void test("web: connect from the directory opens the sign-in in a new tab", async () => {
  connections = [];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: false },
  ];
  const fresh = connection({ status: "pending" });
  extra = (call) =>
    call.method === "POST" && call.path === "/mcp/connections"
      ? { body: { connection: fresh, authorize_url: "https://linear.app/oauth/authorize?x=1" } }
      : undefined;
  await mount();
  await click(byLabel("Connect Linear"));
  const post = calls.find((c) => c.method === "POST");
  assert.deepEqual(post?.body, { preset: "linear", client: "web" });
  assert.equal(opened.length, 1);
  assert.deepEqual(opened[0]!.args, ["", "_blank"]);
  assert.equal(opened[0]!.tab.opener, null);
  assert.equal(opened[0]!.tab.location.href, "https://linear.app/oauth/authorize?x=1");
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), LINEAR_ID);
  assert.match(row(LINEAR_ID).textContent ?? "", /Not connected/);
});

void test("web: a server that needs no sign-in connects with no sign-in tab", async () => {
  connections = [];
  presets = [];
  extra = (call) =>
    call.method === "POST" && call.path === "/mcp/connections"
      ? {
          body: {
            connection: connection({ id: SENTRY_ID, name: "wiki", title: "wiki" }),
            authorize_url: null,
          },
        }
      : undefined;
  await mount();
  await click(buttonByText("Add a server"));
  await type(document.getElementById("mcp-custom-name")!, "wiki");
  await type(document.getElementById("mcp-custom-url")!, "https://mcp.example.com/mcp");
  await click(buttonByText("Connect"));
  assert.equal(opened.length, 1);
  assert.equal(opened[0]!.tab.closed, true);
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), null);
  assert.deepEqual(toastErrors, []);
  assert.match(row(SENTRY_ID).textContent ?? "", /Connected/);
});

void test("web: connect forgets a stale return path before it opens the tab", async () => {
  connections = [];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: false },
  ];
  extra = (call) =>
    call.method === "POST" && call.path === "/mcp/connections"
      ? {
          body: {
            connection: connection({ status: "pending" }),
            authorize_url: "https://linear.app/auth",
          },
        }
      : undefined;
  dom.window.sessionStorage.setItem("skynet.oauth-return.v1", "/submit");
  await mount();
  await click(byLabel("Connect Linear"));
  assert.equal(opened.length, 1);
  assert.equal(opened[0]!.returnPath, null);
  assert.equal(dom.window.sessionStorage.getItem("skynet.oauth-return.v1"), null);
});

void test("web: a failed start closes the blank tab", async () => {
  connections = [];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: false },
  ];
  extra = (call) =>
    call.method === "POST"
      ? { status: 400, body: { detail: { code: "mcp_connection.discovery_failed" } } }
      : undefined;
  await mount();
  await click(byLabel("Connect Linear"));
  assert.equal(opened.length, 1);
  assert.equal(opened[0]!.tab.closed, true);
});

void test("a custom server shows the validation messages before any request", async () => {
  connections = [];
  await mount();
  await click(buttonByText("Add a server"));
  await type(document.getElementById("mcp-custom-name")!, "My Server");
  await type(document.getElementById("mcp-custom-url")!, "http://mcp.example.com/mcp?x=1");
  await click(buttonByText("Connect"));
  const text = document.body.textContent ?? "";
  assert.match(text, /Use 1 to 40 lowercase letters/);
  assert.match(text, /Enter an HTTPS URL without a query/);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);

  extra = (call) =>
    call.method === "POST" && call.path === "/mcp/connections"
      ? {
          body: {
            connection: connection({
              id: SENTRY_ID,
              name: "my-server",
              title: "my-server",
              status: "pending",
            }),
            authorize_url: "https://mcp.example.com/authorize",
          },
        }
      : undefined;
  await type(document.getElementById("mcp-custom-name")!, "my-server");
  await type(document.getElementById("mcp-custom-url")!, "https://mcp.example.com/mcp");
  await click(buttonByText("Connect"));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, {
    name: "my-server",
    url: "https://mcp.example.com/mcp",
    client: "web",
  });
  assert.ok(!document.getElementById("mcp-custom-name"));
});

void test("reconnect starts a new sign-in for the row", async () => {
  connections = [connection({ status: "failed", last_error: "mcp_connection.exchange_failed" })];
  extra = (call) =>
    call.method === "POST" && call.path === `/mcp/connections/${LINEAR_ID}/reconnect`
      ? {
          body: {
            connection: connection({ status: "pending" }),
            authorize_url: "https://linear.app/auth",
          },
        }
      : undefined;
  await mount();
  await click(byLabel("Reconnect Linear"));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, { client: "web" });
  assert.equal(opened[0]!.tab.location.href, "https://linear.app/auth");
});

void test("disconnect asks first, then deletes the row", async () => {
  connections = [connection()];
  extra = (call) => {
    if (call.method !== "DELETE") return undefined;
    connections = [];
    return { status: 204, body: null };
  };
  await mount();
  await click(byLabel("Disconnect Linear"));
  assert.equal(calls.filter((c) => c.method === "DELETE").length, 0);
  assert.match(document.body.textContent ?? "", /Disconnect Linear\?/);
  const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  assert.ok(dialog);
  const confirm = [...dialog.querySelectorAll<HTMLElement>("button")].find(
    (b) => b.textContent?.trim() === "Disconnect",
  );
  assert.ok(confirm);
  await click(confirm);
  assert.deepEqual(
    calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    [`/mcp/connections/${LINEAR_ID}`],
  );
  assert.ok(!document.querySelector(`[data-mcp-connection="${LINEAR_ID}"]`));
});

void test("a disconnected preset shows again under the directory", async () => {
  connections = [connection()];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: true },
  ];
  extra = (call) => {
    if (call.method !== "DELETE") return undefined;
    connections = [];
    return { status: 204, body: null };
  };
  await mount();
  assert.ok(!document.querySelector('[aria-label="Connect Linear"]'));
  await click(byLabel("Disconnect Linear"));
  const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  assert.ok(dialog);
  const confirm = [...dialog.querySelectorAll<HTMLElement>("button")].find(
    (b) => b.textContent?.trim() === "Disconnect",
  );
  assert.ok(confirm);
  await click(confirm);
  assert.ok(byLabel("Connect Linear"));
});

void test("the switch turns the connection off with PATCH", async () => {
  connections = [connection()];
  extra = (call) =>
    call.method === "PATCH" ? { body: connection({ enabled: false }) } : undefined;
  await mount();
  const toggle = byLabel("Use Linear in runs");
  assert.equal(toggle.getAttribute("aria-checked"), "true");
  await click(toggle);
  const patch = calls.find((c) => c.method === "PATCH");
  assert.equal(patch?.path, `/mcp/connections/${LINEAR_ID}`);
  assert.deepEqual(patch?.body, { enabled: false });
  assert.equal(byLabel("Use Linear in runs").getAttribute("aria-checked"), "false");
  assert.match(row(LINEAR_ID).textContent ?? "", /Off/);
});

void test("the switch also turns off a connection that is not connected", async () => {
  // A retired dataset connector has no address, so its row cannot connect again.
  connections = [connection({ name: "retired", status: "error", server_url: "" })];
  extra = (call) =>
    call.method === "PATCH" ? { body: { ...connections[0], enabled: false } } : undefined;
  await mount();
  const toggle = byLabel("Use Linear in runs") as HTMLButtonElement;
  assert.equal(toggle.getAttribute("aria-checked"), "true");
  assert.equal(toggle.disabled, false);
  await click(toggle);
  assert.deepEqual(
    calls.filter((c) => c.method === "PATCH").map((c) => c.body),
    [{ enabled: false }],
  );
  assert.equal(byLabel("Use Linear in runs").getAttribute("aria-checked"), "false");
});

void test("a switch that fails starts no sign-in", async () => {
  connections = [connection({ enabled: false, status: "needs_auth" })];
  extra = (call) => (call.method === "PATCH" ? { status: 500, body: {} } : undefined);
  await mount();
  await click(byLabel("Use Linear in runs"));
  assert.deepEqual(
    calls.filter((c) => c.method !== "GET").map((c) => c.method),
    ["PATCH"],
  );
  assert.equal(opened.length, 0);
  assert.equal(toastErrors.length, 1);
});

void test("a tool mode change calls PATCH with that tool only", async () => {
  connections = [connection()];
  extra = (call) => {
    if (call.method === "GET" && call.path === `/mcp/connections/${LINEAR_ID}/tools`) {
      return {
        body: {
          tools: [
            { name: "search_issues", description: "Search", approval: "prompt" },
            { name: "create_issue", description: null, approval: "prompt" },
          ],
        },
      };
    }
    if (call.method === "PATCH") {
      return { body: connection({ tool_approvals: { create_issue: "approve" } }) };
    }
    return undefined;
  };
  await mount();
  await click(byLabel("Tools of Linear"));
  const group = byLabel("How runs call create_issue");
  const approve = [...group.querySelectorAll<HTMLElement>('[role="radio"]')].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === "Approve",
  );
  assert.ok(approve);
  await click(approve);
  assert.deepEqual(calls.find((c) => c.method === "PATCH")?.body, {
    tool_approvals: { create_issue: "approve" },
  });
  assert.equal(approve.getAttribute("aria-checked"), "true");
});

async function press(el: HTMLElement, key: string) {
  await React.act(async () => {
    el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
  });
  await React.act(flush);
}

function radios(group: HTMLElement): HTMLElement[] {
  return [...group.querySelectorAll<HTMLElement>('[role="radio"]')];
}

/** Mount one Linear tool on "Ask" whose PATCH answers echo the saved modes. */
async function mountModeSlider(): Promise<HTMLElement> {
  connections = [connection()];
  extra = (call) => {
    if (call.method === "GET" && call.path === `/mcp/connections/${LINEAR_ID}/tools`) {
      return { body: { tools: [{ name: "create_issue", description: null, approval: "prompt" }] } };
    }
    if (call.method === "PATCH") {
      const approvals = (call.body as { tool_approvals: Record<string, McpToolApproval> })
        .tool_approvals;
      return { body: connection({ tool_approvals: approvals }) };
    }
    return undefined;
  };
  await mount();
  await click(byLabel("Tools of Linear"));
  return byLabel("How runs call create_issue");
}

function checkedLabel(group: HTMLElement): string | null {
  return (
    radios(group)
      .find((r) => r.getAttribute("aria-checked") === "true")
      ?.getAttribute("aria-label") ?? null
  );
}

void test("the mode slider has one tab stop: the selected mode", async () => {
  const group = await mountModeSlider();
  assert.deepEqual(
    radios(group).map((r) => [r.getAttribute("aria-label"), r.tabIndex]),
    [
      ["Auto", -1],
      ["Ask", 0],
      ["Approve", -1],
    ],
  );
});

void test("arrow keys move and select the mode, and focus follows", async () => {
  const group = await mountModeSlider();
  const ask = radios(group)[1]!;
  ask.focus();
  await press(ask, "ArrowRight");
  assert.equal(checkedLabel(group), "Approve");
  assert.equal(document.activeElement?.getAttribute("aria-label"), "Approve");
  assert.equal((document.activeElement as HTMLElement).tabIndex, 0);
  await press(document.activeElement as HTMLElement, "ArrowLeft");
  await press(document.activeElement as HTMLElement, "ArrowLeft");
  assert.equal(checkedLabel(group), "Auto");
  assert.equal(document.activeElement?.getAttribute("aria-label"), "Auto");
  assert.deepEqual(
    calls.filter((c) => c.method === "PATCH").map((c) => c.body),
    [
      { tool_approvals: { create_issue: "approve" } },
      { tool_approvals: { create_issue: "prompt" } },
      { tool_approvals: { create_issue: "auto" } },
    ],
  );
});

void test("in RTL, ArrowRight moves back and ArrowLeft moves forward", async () => {
  const group = await mountModeSlider();
  // Switch after mount so the labels stay English; the keys read the direction on each press.
  setClientLocale("he");
  try {
    const ask = radios(group)[1]!;
    ask.focus();
    await press(ask, "ArrowRight");
    assert.equal(checkedLabel(group), "Auto");
    assert.equal(document.activeElement?.getAttribute("aria-label"), "Auto");
    await press(document.activeElement as HTMLElement, "ArrowLeft");
    await press(document.activeElement as HTMLElement, "ArrowLeft");
    assert.equal(checkedLabel(group), "Approve");
    assert.equal(document.activeElement?.getAttribute("aria-label"), "Approve");
  } finally {
    setClientLocale("en");
  }
});

void test("while a save is pending, the slider is locked and sends no second PATCH", async () => {
  const group = await mountModeSlider();
  const serve = globalThis.fetch;
  // Each PATCH waits for the test to answer it; `sent` counts them as they start.
  let sent = 0;
  let answer: () => void = () => undefined;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "PATCH") {
      sent += 1;
      await new Promise<void>((done) => (answer = done));
    }
    return serve(input, init);
  }) as typeof fetch;
  try {
    const [auto, , approve] = radios(group);
    await click(approve!);
    assert.equal(sent, 1);
    assert.deepEqual(
      radios(group).map((r) => r.getAttribute("aria-disabled")),
      ["true", "true", "true"],
    );
    await click(auto!);
    const keys = ["ArrowLeft", "ArrowRight", "Home", "End"].map((key) => {
      const event = new dom.window.KeyboardEvent("keydown", {
        key,
        bubbles: true,
        cancelable: true,
      });
      approve!.dispatchEvent(event);
      return event.defaultPrevented;
    });
    // The keys do not scroll the page, and they change nothing.
    assert.deepEqual(keys, [true, true, true, true]);
    await React.act(flush);
    assert.equal(sent, 1);
    assert.equal(checkedLabel(group), "Approve");
    await React.act(async () => {
      answer();
      await flush();
    });
    await React.act(flush);
    assert.deepEqual(
      calls.filter((c) => c.method === "PATCH").map((c) => c.body),
      [{ tool_approvals: { create_issue: "approve" } }],
    );
    assert.deepEqual(
      radios(group).map((r) => r.getAttribute("aria-disabled")),
      [null, null, null],
    );
  } finally {
    globalThis.fetch = serve;
  }
});

void test("a mode the slider does not know still leaves one tab stop", async () => {
  connections = [connection()];
  extra = (call) => {
    if (call.method === "GET" && call.path === `/mcp/connections/${LINEAR_ID}/tools`) {
      return { body: { tools: [{ name: "create_issue", description: null, approval: "later" }] } };
    }
    return undefined;
  };
  await mount();
  await click(byLabel("Tools of Linear"));
  assert.deepEqual(
    radios(byLabel("How runs call create_issue")).map((r) => r.tabIndex),
    [0, -1, -1],
  );
});

void test("a slow tool list shows bones and a progress line until the server answers", async () => {
  try {
    connections = [connection()];
    let answer: () => void = () => {};
    const wait = new Promise<void>((done) => (answer = done));
    extra = (call) =>
      call.method === "GET" && call.path === `/mcp/connections/${LINEAR_ID}/tools`
        ? {
            body: { tools: [{ name: "search_issues", description: "Search", approval: "auto" }] },
            wait,
          }
        : undefined;
    await mount();
    await click(byLabel("Tools of Linear"));
    const progress = () => row(LINEAR_ID).querySelector("[role=progressbar]");
    assert.ok(row(LINEAR_ID).querySelector("[role=status]"), "the bones show");
    assert.ok(!progress(), "a short read shows no progress line");
    await skipFiveSeconds();
    assert.equal(progress()?.getAttribute("aria-label"), "Loading…");
    assert.ok(!row(LINEAR_ID).querySelector("[role=status] [role=progressbar]"));
    answer();
    await React.act(flush);
    assert.ok(!progress());
    assert.ok(expectedWait("connectors:tools"), "the next list has an estimate");
    const times = Object.keys({ ...dom.window.localStorage }).filter((k) => k.includes("wait:"));
    assert.ok(times.length > 0);
    assert.ok(!times.some((k) => k.includes(LINEAR_ID)), "no id in the store of times");
    assert.match(row(LINEAR_ID).textContent ?? "", /Search issues/);
  } finally {
    mock.restoreAll();
  }
});

void test("screen readers read the tool totals of each mode", async () => {
  connections = [connection()];
  extra = (call) => {
    if (call.method === "GET" && call.path === `/mcp/connections/${LINEAR_ID}/tools`) {
      return {
        body: {
          tools: [
            { name: "search_issues", description: "Search", approval: "auto" },
            { name: "create_issue", description: null, approval: "prompt" },
            { name: "delete_issue", description: null, approval: "prompt" },
          ],
        },
      };
    }
    return undefined;
  };
  await mount();
  await click(byLabel("Tools of Linear"));
  const totals = [...document.querySelectorAll<HTMLElement>(".sr-only")].map(
    (el) => el.textContent,
  );
  assert.deepEqual(
    totals.filter((t) => /^(Auto|Ask|Approve): \d+$/.test(t ?? "")),
    ["Auto: 1", "Ask: 2", "Approve: 0"],
  );
  assert.ok(!document.querySelector('span[aria-label="Ask: 2"]'));
});

void test("a failed tool save puts back only that tool, not a save that worked", async () => {
  connections = [connection()];
  extra = (call) => {
    if (call.method === "GET" && call.path === `/mcp/connections/${LINEAR_ID}/tools`) {
      return {
        body: {
          tools: [
            { name: "search_issues", description: "Search", approval: "prompt" },
            { name: "create_issue", description: null, approval: "prompt" },
          ],
        },
      };
    }
    if (call.method === "PATCH") {
      const approvals = (call.body as { tool_approvals: Record<string, McpToolApproval> })
        .tool_approvals;
      if ("create_issue" in approvals) return { status: 500, body: { detail: "boom" } };
      return { body: connection({ tool_approvals: approvals }) };
    }
    return undefined;
  };
  await mount();
  await click(byLabel("Tools of Linear"));
  const approveOf = (tool: string) => {
    const el = [
      ...byLabel(`How runs call ${tool}`).querySelectorAll<HTMLElement>('[role="radio"]'),
    ].find((b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === "Approve");
    assert.ok(el);
    return el;
  };
  // Both saves start before either answers.
  await React.act(async () => {
    approveOf("create_issue").dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    approveOf("search_issues").dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
  await React.act(flush);
  assert.equal(calls.filter((c) => c.method === "PATCH").length, 2);
  assert.equal(approveOf("create_issue").getAttribute("aria-checked"), "false");
  assert.equal(approveOf("search_issues").getAttribute("aria-checked"), "true");
});

void test("web callback: the handle is read from the fragment, cleared, and sent in the body", async () => {
  const handle = "h4ndle_secret-VALUE";
  dom.reconfigure({
    url: `https://example.test/?settings=connectors&mcp=authorized&connection=${LINEAR_ID}#handle=${handle}`,
  });
  connections = [connection({ status: "pending" })];
  let urlAtFinish = "";
  extra = (call) => {
    if (call.method === "POST" && call.path === `/mcp/connections/${LINEAR_ID}/finish`) {
      urlAtFinish = dom.window.location.href;
      connections = [connection()];
      return { body: connection() };
    }
    return undefined;
  };
  await mount();
  const finish = calls.find((c) => c.path.endsWith("/finish"));
  assert.deepEqual(finish?.body, { handle });
  // The fragment and the callback params are gone before the request runs.
  assert.equal(urlAtFinish, "https://example.test/?settings=connectors");
  assert.equal(dom.window.location.href, "https://example.test/?settings=connectors");
  for (const call of calls) assert.ok(!call.url.includes(handle), `handle in ${call.url}`);
  for (const line of logged) assert.ok(!line.includes(handle), "handle in a log");
  assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
});

void test("web callback: the row is busy and the wait shows until the finish answers", async () => {
  try {
    dom.reconfigure({
      url: `https://example.test/?settings=connectors&mcp=authorized&connection=${LINEAR_ID}#handle=h`,
    });
    connections = [connection({ status: "pending" })];
    let answer: () => void = () => {};
    const wait = new Promise<void>((done) => (answer = done));
    extra = (call) => (call.path.endsWith("/finish") ? { body: connection(), wait } : undefined);
    await mount();
    const busyButtons = () =>
      [...row(LINEAR_ID).querySelectorAll("button")].filter((b) => b.disabled).length;
    assert.ok(busyButtons() > 0, "the row does not start a second sign-in");
    await skipFiveSeconds();
    const line = document.querySelector("[role=progressbar]");
    assert.equal(line?.getAttribute("aria-label"), "Signing in…");
    connections = [connection()];
    answer();
    await React.act(flush);
    assert.ok(!document.querySelector("[role=progressbar]"));
    assert.equal(busyButtons(), 0);
    assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
  } finally {
    mock.restoreAll();
  }
});

void test("web callback: a decline shows the error on its row, which stays not connected", async () => {
  dom.window.localStorage.setItem("skynet.mcp.pending", LINEAR_ID);
  dom.reconfigure({
    url: `https://example.test/?settings=connectors&mcp=failed&error=mcp_connection.declined&connection=${LINEAR_ID}`,
  });
  connections = [connection({ status: "pending" })];
  await mount();
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  assert.equal(dom.window.location.href, "https://example.test/?settings=connectors");
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), null);
  assert.match(row(LINEAR_ID).textContent ?? "", /The sign-in did not complete\./);
  assert.match(row(LINEAR_ID).textContent ?? "", /Not connected/);
});

void test("web callback: a failure with no connection id shows only a toast", async () => {
  dom.window.localStorage.setItem("skynet.mcp.pending", LINEAR_ID);
  dom.reconfigure({
    url: "https://example.test/?settings=connectors&mcp=failed&error=mcp_connection.declined",
  });
  connections = [connection({ status: "pending" })];
  await mount();
  assert.equal(dom.window.location.href, "https://example.test/?settings=connectors");
  assert.deepEqual(toastErrors, ["The sign-in did not complete. Connect again to retry."]);
  assert.doesNotMatch(row(LINEAR_ID).textContent ?? "", /The sign-in did not complete\./);
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), LINEAR_ID);
  assert.equal(calls.filter((c) => c.method === "GET" && c.path === "/mcp/connections").length, 1);
});

void test("web: a sign-in that ends in its tab after this tab got focus loads the result", async () => {
  connections = [connection({ status: "pending" })];
  extra = (call) =>
    call.method === "POST" && call.path.endsWith("/reconnect")
      ? {
          body: {
            connection: connection({ status: "pending" }),
            authorize_url: "https://linear.app/auth",
          },
        }
      : undefined;
  await mount();
  await click(byLabel("Connect Linear"));
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), LINEAR_ID);
  await React.act(async () => {
    dom.window.dispatchEvent(new dom.window.FocusEvent("focus"));
  });
  await React.act(flush);
  assert.match(row(LINEAR_ID).textContent ?? "", /Not connected/);
  // The callback tab finishes and removes the key.
  connections = [connection()];
  dom.window.localStorage.removeItem("skynet.mcp.pending");
  await React.act(async () => {
    dom.window.dispatchEvent(
      new dom.window.StorageEvent("storage", { key: "skynet.mcp.pending", newValue: null }),
    );
  });
  await React.act(flush);
  assert.doesNotMatch(row(LINEAR_ID).textContent ?? "", /Not connected/);
  assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
});

void test("web: the callback tab tells other tabs after each finish, with no id or handle", async () => {
  dom.reconfigure({
    url: `https://example.test/?settings=connectors&mcp=authorized&connection=${LINEAR_ID}#handle=tab-handle`,
  });
  connections = [connection({ status: "pending" })];
  extra = (call) =>
    call.method === "POST" && call.path === `/mcp/connections/${LINEAR_ID}/finish`
      ? { body: connection() }
      : undefined;
  await mount();
  const changed = dom.window.localStorage.getItem("skynet.mcp.changed");
  assert.ok(changed && /^\d+$/.test(changed));
});

void test("web: two sign-ins open, the older one ends in its tab, and this tab reloads", async () => {
  connections = [
    connection({ status: "pending" }),
    connection({ id: GITHUB_ID, name: "github", title: "GitHub", status: "pending" }),
  ];
  extra = (call) => {
    if (call.method !== "POST" || !call.path.endsWith("/reconnect")) return undefined;
    const id = call.path.split("/")[3];
    const started = connections.find((c) => c.id === id);
    return { body: { connection: started, authorize_url: "https://example.test/auth" } };
  };
  await mount();
  await click(byLabel("Connect Linear"));
  await click(byLabel("Connect GitHub"));
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), GITHUB_ID);
  // The Linear tab finishes: the pending key stays GitHub's, and the changed key is written.
  connections = [
    connection(),
    connection({ id: GITHUB_ID, name: "github", title: "GitHub", status: "pending" }),
  ];
  const lists = () => calls.filter((c) => c.method === "GET" && c.path === "/mcp/connections");
  const before = lists().length;
  dom.window.localStorage.setItem("skynet.mcp.changed", "1");
  await React.act(async () => {
    dom.window.dispatchEvent(
      new dom.window.StorageEvent("storage", { key: "skynet.mcp.changed", newValue: "1" }),
    );
  });
  await React.act(flush);
  assert.equal(lists().length, before + 1);
  assert.doesNotMatch(row(LINEAR_ID).textContent ?? "", /Not connected/);
  assert.match(row(GITHUB_ID).textContent ?? "", /Not connected/);
});

void test("web: a blocked sign-in tab shows an error and starts nothing", async () => {
  connections = [];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: false },
  ];
  blockPopup = true;
  await mount();
  await click(byLabel("Connect Linear"));
  assert.deepEqual(toastErrors, [
    "The browser blocked the sign-in tab. Allow pop-ups for this site and try again.",
  ]);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), null);
  assert.ok(byLabel("Connect Linear"));
});

let macFailures = 0;

/** Mark the Mac as linked to a hosted account, as the cached identity does. */
function linkMac() {
  dom.window.localStorage.setItem(
    "skynet.local.hosted-identity",
    JSON.stringify({ name: "Test", email: null }),
  );
}

/**
 * Turn on local mode, fake the Mac preload bridge and start the window-wide
 * finish handler, as the settings provider does. Returns the event sender;
 * `macFailures` counts the calls that open Settings → Connectors. `finish`
 * replaces the finish request, for a slow server.
 */
function fakeMac(finish?: typeof finishMcpConnection) {
  testWindow.__APP_ENV__ = { localMode: true };
  linkMac();
  const listeners = new Set<(change: McpDesktopCallback) => void>();
  const bridge = {
    onConnectorsChanged: (listener: (change: McpDesktopCallback) => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
  testWindow.skynetDesktop = bridge;
  macFailures = 0;
  stopMac = startMcpDesktopFinish(
    bridge,
    () => {
      macFailures += 1;
    },
    finish,
  );
  return async (change: McpDesktopCallback) => {
    await React.act(async () => {
      for (const listener of listeners) listener(change);
    });
    await React.act(flush);
  };
}

void test("mac: connect sends client mac, opens the system browser and finishes on the event", async () => {
  const send = fakeMac();
  connections = [];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: false },
  ];
  extra = (call) => {
    if (call.method === "POST" && call.path === "/mcp/connections") {
      connections = [connection({ status: "pending" })];
      return { body: { connection: connections[0], authorize_url: "https://linear.app/auth" } };
    }
    if (call.method === "POST" && call.path === `/mcp/connections/${LINEAR_ID}/finish`) {
      connections = [connection()];
      return { body: connection() };
    }
    return undefined;
  };
  await mount();
  await click(byLabel("Connect Linear"));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, {
    preset: "linear",
    client: "mac",
  });
  // The remote server lives on the linked hosted account, so its token never reaches the Mac.
  assert.ok(
    calls
      .filter((c) => c.path.startsWith("/mcp/connections") && c.method !== "GET")
      .every((c) => c.hosted),
  );
  assert.deepEqual(
    opened.map((o) => o.args),
    [["https://linear.app/auth", "_blank", "noopener,noreferrer"]],
  );
  assert.equal(dom.window.localStorage.getItem("skynet.mcp.pending"), null);

  const handle = "mac-handle_123";
  await send({ status: "authorized", connection: LINEAR_ID, handle, error: null });
  const finishes = calls.filter((c) => c.path.endsWith("/finish"));
  assert.equal(finishes.length, 1, "only the window-wide handler finishes");
  assert.ok(finishes[0]?.hosted, "the finish goes to the hosted account");
  const finish = finishes[0];
  assert.deepEqual(finish?.body, { handle });
  assert.ok(!finish?.url.includes(handle));
  for (const line of logged) assert.ok(!line.includes(handle), "handle in a log");
  assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
});

// SKY-1303: the staging app has its own URL scheme, so its sign-in comes back to it.
void test("staging mac: connect sends client mac-staging", async () => {
  fakeMac();
  testWindow.__APP_ENV__ = { localMode: true, appUrlScheme: "skynet-staging" };
  connections = [];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: false },
  ];
  extra = (call) =>
    call.method === "POST" && call.path === "/mcp/connections"
      ? {
          body: {
            connection: connection({ status: "pending" }),
            authorize_url: "https://linear.app/auth",
          },
        }
      : undefined;
  await mount();
  await click(byLabel("Connect Linear"));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, {
    preset: "linear",
    client: "mac-staging",
  });
});

void test("mac: a failed event refreshes the list and shows the error on the row", async () => {
  const send = fakeMac();
  connections = [connection({ status: "pending" })];
  extra = (call) =>
    call.method === "POST" && call.path.endsWith("/reconnect")
      ? {
          body: {
            connection: connection({ status: "pending" }),
            authorize_url: "https://linear.app/auth",
          },
        }
      : undefined;
  await mount();
  await click(byLabel("Connect Linear"));
  const before = calls.filter(
    (c) => c.method === "GET" && c.hosted && c.path === "/mcp/connections",
  ).length;
  await send({
    status: "failed",
    connection: LINEAR_ID,
    handle: null,
    error: "mcp_connection.declined",
  });
  const afterCount = calls.filter(
    (c) => c.method === "GET" && c.hosted && c.path === "/mcp/connections",
  ).length;
  assert.equal(afterCount, before + 1);
  assert.match(row(LINEAR_ID).textContent ?? "", /The sign-in did not complete\./);
  assert.match(row(LINEAR_ID).textContent ?? "", /Not connected/);
  assert.equal(macFailures, 1);
});

void test("mac: a sign-in finishes after Settings closes, and a failure shows on its row when it opens", async () => {
  const send = fakeMac();
  connections = [connection({ status: "pending" })];
  extra = (call) => {
    if (call.method === "POST" && call.path === `/mcp/connections/${LINEAR_ID}/finish`) {
      connections = [connection()];
      return { body: connection() };
    }
    return undefined;
  };
  // No list is mounted: the user closed Settings during the browser sign-in.
  await send({ status: "authorized", connection: LINEAR_ID, handle: "late-handle", error: null });
  assert.equal(calls.filter((c) => c.path.endsWith("/finish")).length, 1);
  assert.equal(macFailures, 0);

  await send({
    status: "failed",
    connection: GITHUB_ID,
    handle: null,
    error: "mcp_connection.declined",
  });
  assert.equal(macFailures, 1, "a failure opens Settings → Connectors");
  connections = [
    connection({ status: "pending" }),
    connection({ id: GITHUB_ID, name: "github", title: "GitHub", status: "pending" }),
  ];
  await mount();
  assert.match(row(GITHUB_ID).textContent ?? "", /The sign-in did not complete\./);
  assert.doesNotMatch(row(LINEAR_ID).textContent ?? "", /The sign-in did not complete\./);
});

void test("mac: two sign-ins open, a decline of one shows on its row and the other stays pending", async () => {
  const send = fakeMac();
  connections = [
    connection({ status: "pending" }),
    connection({ id: GITHUB_ID, name: "github", title: "GitHub", status: "pending" }),
  ];
  extra = (call) => {
    if (call.method !== "POST" || !call.path.endsWith("/reconnect")) return undefined;
    const id = call.path.split("/")[3];
    const started = connections.find((c) => c.id === id);
    return { body: { connection: started, authorize_url: "https://example.test/auth" } };
  };
  await mount();
  await click(byLabel("Connect Linear"));
  await click(byLabel("Connect GitHub"));
  await send({
    status: "failed",
    connection: LINEAR_ID,
    handle: null,
    error: "mcp_connection.declined",
  });
  assert.match(row(LINEAR_ID).textContent ?? "", /The sign-in did not complete\./);
  assert.doesNotMatch(row(GITHUB_ID).textContent ?? "", /The sign-in did not complete\./);
  // GitHub still waits for its sign-in: its row shows only the short status.
  assert.match(row(GITHUB_ID).textContent ?? "", /Not connected/);
});

void test("mac: a failure with no connection id shows only a toast", async () => {
  const send = fakeMac();
  connections = [connection({ status: "pending" })];
  extra = (call) =>
    call.method === "POST" && call.path.endsWith("/reconnect")
      ? {
          body: {
            connection: connection({ status: "pending" }),
            authorize_url: "https://linear.app/auth",
          },
        }
      : undefined;
  await mount();
  await click(byLabel("Connect Linear"));
  const lists = () => calls.filter((c) => c.method === "GET" && c.path === "/mcp/connections");
  const before = lists().length;
  await send({
    status: "failed",
    connection: null,
    handle: null,
    error: "mcp_connection.declined",
  });
  assert.deepEqual(toastErrors, ["The sign-in did not complete. Connect again to retry."]);
  assert.doesNotMatch(row(LINEAR_ID).textContent ?? "", /The sign-in did not complete\./);
  assert.equal(lists().length, before);
});

void test("mac: a pending row shows only 'Not connected' by its dot, also after a focus", async () => {
  fakeMac();
  connections = [connection({ status: "pending" })];
  extra = (call) =>
    call.method === "POST" && call.path.endsWith("/reconnect")
      ? {
          body: {
            connection: connection({ status: "pending" }),
            authorize_url: "https://linear.app/auth",
          },
        }
      : undefined;
  await mount();
  await click(byLabel("Connect Linear"));
  await React.act(async () => {
    dom.window.dispatchEvent(new dom.window.FocusEvent("focus"));
  });
  await React.act(() => new Promise((done) => setTimeout(done, 1700)));
  assert.doesNotMatch(document.body.textContent ?? "", /Connection not finished|Click Connect/);
  const badge = [...row(LINEAR_ID).querySelectorAll<HTMLElement>("span")].find(
    (el) => el.textContent?.trim() === "Not connected",
  );
  assert.ok(badge, "the status label");
  assert.match(badge.className, /whitespace-nowrap/);
  assert.ok(byLabel("Connect Linear"), "the Connect button stays");
});

void test("mac: a slow finish ends with the row connected", async () => {
  let answer: (() => void) | undefined;
  const send = fakeMac(async () => {
    await new Promise<void>((done) => {
      answer = done;
    });
    connections = [connection()];
    return connection();
  });
  connections = [connection({ status: "pending" })];
  await mount();
  await send({ status: "authorized", connection: LINEAR_ID, handle: "slow-handle", error: null });
  assert.ok(answer, "the finish started");
  await React.act(async () => {
    answer?.();
  });
  await React.act(flush);
  assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
});

/** One dataset link of `GET /connectors`, with its OAuth path open or shut. */
function link(provider: string, over: Partial<ConnectorStatus> = {}): ConnectorStatus {
  return {
    provider,
    connected: false,
    status: null,
    account_label: null,
    auth_method: null,
    oauth_available: false,
    connected_at: null,
    ...over,
  } as ConnectorStatus;
}

/** A dataset row: the backend names it by provider and gives it no server URL. */
function dataset(provider: string, title: string, over: Partial<McpConnection> = {}) {
  return connection({ id: `ds-${provider}`, name: provider, title, server_url: "", ...over });
}

void test("dataset rows show each status, 'Built in by Skynet' and no host", async () => {
  connections = [
    dataset("huggingface", "Hugging Face"),
    dataset("notion", "Notion", { status: "needs_auth" }),
    dataset("langfuse", "Langfuse", { enabled: false }),
  ];
  await mount();
  assert.match(row("ds-huggingface").textContent ?? "", /Connected/);
  assert.match(row("ds-notion").textContent ?? "", /Needs sign-in/);
  assert.match(row("ds-langfuse").textContent ?? "", /Off/);
  for (const id of ["ds-huggingface", "ds-notion", "ds-langfuse"]) {
    assert.match(row(id).textContent ?? "", /Built in by Skynet/);
    assert.ok(!row(id).querySelector('[dir="ltr"]'));
  }
  // The same switch, reconnect and disconnect controls as a remote row.
  assert.ok(byLabel("Disconnect Hugging Face"));
  assert.ok(byLabel("Reconnect Notion"));
});

// SKY-1321: every data source connects as a built-in MCP server, so the
// directory shows its preset and no separate dataset connect button.
void test("a data source shows its MCP preset and no dataset connect button", async () => {
  connections = [];
  presets = [
    { name: "notion", title: "Notion", url: "https://mcp.notion.com/mcp", connected: false },
    { name: "kaggle", title: "Kaggle", url: "https://www.kaggle.com/mcp", connected: false },
  ];
  links = [link("notion", { oauth_available: true }), link("github", { oauth_available: true })];
  await mount();
  assert.ok(!document.querySelector("[data-dataset-connect]"));
  assert.equal(byLabel("Connect Notion").getAttribute("data-mcp-connect"), "notion");
  assert.equal(byLabel("Connect Kaggle").getAttribute("data-mcp-connect"), "kaggle");
  assert.ok(!document.querySelector('[aria-label="Connect GitHub"]'));
  // A linked provider hides its preset: it links once.
  unmount?.();
  document.body.innerHTML = "";
  links = [link("notion", { oauth_available: true, connected: true, status: "connected" })];
  await mount();
  assert.ok(!document.querySelector('[aria-label="Connect Notion"]'));
  assert.ok(byLabel("Connect Kaggle"));
});

// SKY-1321: an old dataset row of a provider that is now a remote preset
// serves no tools. It must not hide the preset or say it is connected.
void test("a retired dataset row shows not connected and keeps its preset in the directory", async () => {
  const kaggleId = "33333333-3333-4333-8333-333333333333";
  connections = [
    connection({
      id: kaggleId,
      name: "kaggle",
      title: "Kaggle",
      server_url: "",
      status: "connected",
    }),
  ];
  presets = [
    { name: "kaggle", title: "Kaggle", url: "https://www.kaggle.com/mcp", connected: false },
  ];
  extra = (call) =>
    call.method === "POST" && call.path === "/mcp/connections"
      ? {
          body: {
            connection: connection({
              id: kaggleId,
              name: "kaggle",
              title: "Kaggle",
              server_url: "",
            }),
            authorize_url: "https://www.kaggle.com/oauth/authorize?x=1",
          },
        }
      : undefined;
  await mount();
  assert.equal(byLabel("Connect Kaggle").getAttribute("data-mcp-connect"), "kaggle");
  const text = row(kaggleId).textContent ?? "";
  assert.doesNotMatch(text, /Connected/);
  assert.match(text, /Not connected/);
  assert.ok(!document.querySelector('[aria-label="Tools of Kaggle"]'));
  // Its reconnect connects the preset, which takes the old row.
  await click(byLabel("Reconnect Kaggle"));
  const post = calls.find((c) => c.method === "POST");
  assert.deepEqual(post?.body, { preset: "kaggle", client: "web" });
  assert.equal(opened.at(-1)!.tab.location.href, "https://www.kaggle.com/oauth/authorize?x=1");
});

// SKY-1321: on the Mac the preset connects on the hosted account, so the old
// local row stays; it must not show next to the live row.
void test("mac: a retired local dataset row hides once its preset connects on hosted", async () => {
  fakeMac();
  macConnections = [
    connection({
      id: "44444444-4444-4444-8444-444444444444",
      name: "kaggle",
      title: "Kaggle",
      server_url: "",
      status: "connected",
    }),
  ];
  connections = [
    connection({
      id: "55555555-5555-4555-8555-555555555555",
      name: "kaggle",
      title: "Kaggle",
      server_url: "https://www.kaggle.com/mcp",
      status: "connected",
    }),
  ];
  await mount();
  assert.ok(
    !document.querySelector('[data-mcp-connection="44444444-4444-4444-8444-444444444444"]'),
  );
  assert.ok(row("55555555-5555-4555-8555-555555555555"));
});

void test("mac: a connection row shows the logo of its server's host", async () => {
  fakeMac();
  const icon = "data:image/png;base64,iVBORw0KGgo=";
  connections = [connection({ status: "connected", server_url: "https://logo.acme.com/mcp?k=v" })];
  extra = (call) => (call.path === "/local/mcp/icon" ? { body: { icon } } : undefined);
  await mount();
  assert.equal(row(LINEAR_ID).querySelector("img")?.getAttribute("src"), icon);
  assert.deepEqual(
    calls.filter((c) => c.path === "/local/mcp/icon").map((c) => [...new URL(c.url).searchParams]),
    [[["host", "logo.acme.com"]]],
  );
});

// Langfuse's MCP server takes no OAuth sign-in, so it keeps its pasted keys.
void test("mac: Langfuse opens its key form and nothing else", async () => {
  testWindow.__APP_ENV__ = { localMode: true };
  connections = [];
  links = [link("langfuse")];
  await mount();
  await click(byLabel("Add a key for Langfuse"));
  assert.ok(document.querySelector('[data-dataset-form="langfuse"]'));
  assert.equal(opened.length, 0);
  // Only the read of the link state may go out; no link starts.
  assert.ok(
    !calls.some(
      (c) =>
        (c.path.includes("/hosted-link/") && c.method !== "GET") || c.path.endsWith("/oauth/start"),
    ),
  );
});

void test("a key provider opens an empty form; an error shows a toast, a save reloads", async () => {
  connections = [];
  links = [link("langfuse")];
  let fail = true;
  extra = (call) => {
    if (call.method !== "PUT" || call.path !== "/connectors/langfuse/credentials") return undefined;
    if (fail) return { status: 400, body: { detail: "bad key" } };
    connections = [dataset("langfuse", "Langfuse")];
    links = [link("langfuse", { connected: true, status: "connected" })];
    return { body: { connectors: links } };
  };
  await mount();
  await click(byLabel("Add a key for Langfuse"));
  const form = document.querySelector<HTMLElement>('[data-dataset-form="langfuse"]');
  assert.ok(form);
  const publicKey = form.querySelector<HTMLInputElement>("#connector-langfuse-public_key");
  const secretKey = form.querySelector<HTMLInputElement>("#connector-langfuse-secret_key");
  assert.ok(publicKey && secretKey);
  assert.equal(publicKey.value, "");
  await type(publicKey, "  pk-test  ");
  await type(secretKey, "sk-test");
  await click(buttonByText("Save key"));
  const put = calls.find((c) => c.method === "PUT");
  assert.deepEqual(put?.body, { fields: { public_key: "pk-test", secret_key: "sk-test" } });
  assert.equal(toastErrors.length, 1);
  assert.ok(document.querySelector('[data-dataset-form="langfuse"]'));
  fail = false;
  await click(buttonByText("Save key"));
  await React.act(flush);
  assert.ok(!document.querySelector('[data-dataset-form="langfuse"]'));
  assert.match(row("ds-langfuse").textContent ?? "", /Connected/);
});

void test("a dataset row reconnect with a form opens the form on the row, empty", async () => {
  connections = [dataset("langfuse", "Langfuse", { status: "needs_auth" })];
  links = [link("langfuse")];
  await mount();
  await click(byLabel("Reconnect Langfuse"));
  const form = row("ds-langfuse").querySelector<HTMLElement>('[data-dataset-form="langfuse"]');
  assert.ok(form);
  assert.equal(form.querySelector<HTMLInputElement>("#connector-langfuse-public_key")?.value, "");
});

void test("disconnect of a dataset row deletes it and the stored credential", async () => {
  connections = [dataset("langfuse", "Langfuse")];
  links = [link("langfuse", { connected: true, status: "connected" })];
  extra = (call) => {
    if (call.method !== "DELETE") return undefined;
    connections = [];
    if (call.path === "/connectors/langfuse") links = [link("langfuse")];
    return call.path.startsWith("/connectors/")
      ? { body: { connectors: links } }
      : { status: 204, body: null };
  };
  await mount();
  await click(byLabel("Disconnect Langfuse"));
  const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  assert.ok(dialog);
  const confirm = [...dialog.querySelectorAll<HTMLElement>("button")].find(
    (b) => b.textContent?.trim() === "Disconnect",
  );
  assert.ok(confirm);
  await click(confirm);
  assert.deepEqual(
    calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    ["/mcp/connections/ds-langfuse", "/connectors/langfuse"],
  );
  assert.ok(!document.querySelector('[data-mcp-connection="ds-langfuse"]'));
  // The key button comes back under the directory.
  assert.ok(byLabel("Add a key for Langfuse"));
});

void test("a deep link to a key provider opens its form", async () => {
  connections = [];
  links = [link("langfuse")];
  await mount("langfuse");
  assert.ok(document.querySelector('[data-dataset-form="langfuse"]'));
});

/** Click the danger button of the open confirm dialog. */
async function confirmDialog() {
  const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  assert.ok(dialog);
  const confirm = [...dialog.querySelectorAll<HTMLElement>("button")].find(
    (b) => b.textContent?.trim() === "Disconnect",
  );
  assert.ok(confirm);
  await click(confirm);
}

function linkRow(provider: string): HTMLElement {
  const el = document.querySelector<HTMLElement>(`[data-dataset-link="${provider}"]`);
  assert.ok(el, `no link row ${provider}`);
  return el;
}

void test("a link with no dataset row (a pasted key) shows as connected and removes its credential", async () => {
  testWindow.__APP_ENV__ = { localMode: true };
  connections = [];
  links = [
    link("langfuse", {
      connected: true,
      status: "connected",
      account_label: "octo-user",
      auth_method: "token",
    }),
  ];
  extra = (call) => {
    if (call.method !== "DELETE" || call.path !== "/connectors/langfuse") return undefined;
    links = [link("langfuse")];
    return { body: { connectors: links } };
  };
  await mount();
  const el = linkRow("langfuse");
  assert.match(el.textContent ?? "", /Connected/);
  assert.match(el.textContent ?? "", /octo-user/);
  assert.match(el.textContent ?? "", /Built in by Skynet/);
  assert.ok(!document.querySelector('[aria-label="Add a key for Langfuse"]'));
  await click(byLabel("Disconnect Langfuse"));
  await confirmDialog();
  assert.deepEqual(
    calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    ["/connectors/langfuse"],
  );
  assert.ok(!document.querySelector('[data-dataset-link="langfuse"]'));
  assert.ok(byLabel("Add a key for Langfuse"));
});

void test("a sign-in provider with fields offers sign-in and a pasted key on reconnect", async () => {
  connections = [dataset("notion", "Notion", { status: "needs_auth" })];
  links = [link("notion", { oauth_available: true })];
  await mount();
  assert.ok(byLabel("Reconnect Notion"));
  await click(byLabel("Add a key for Notion"));
  assert.ok(row("ds-notion").querySelector('[data-dataset-form="notion"]'));
  assert.equal(opened.length, 0);
});

void test("a rejected credential shows the account, the hint and both reconnect ways", async () => {
  connections = [dataset("notion", "Notion")];
  links = [
    link("notion", {
      oauth_available: true,
      connected: true,
      status: "invalid",
      account_label: "octo-user",
    }),
  ];
  await mount();
  const el = row("ds-notion");
  assert.match(el.textContent ?? "", /octo-user/);
  assert.match(el.textContent ?? "", /Notion rejected the stored credentials/);
  assert.ok(byLabel("Reconnect Notion"));
  assert.ok(byLabel("Add a key for Notion"));
});

void test("a custom server with a provider's name does not hide the provider's link", async () => {
  connections = [connection({ id: GITHUB_ID, name: "notion", title: "My Notion" })];
  // The backend links the provider but makes no dataset row; the link still shows.
  links = [link("notion", { oauth_available: true, connected: true, status: "connected" })];
  await mount();
  assert.ok(row(GITHUB_ID));
  assert.match(linkRow("notion").textContent ?? "", /Connected/);
});

void test("when the links fail to load, the list shows the error and a retry", async () => {
  connections = [dataset("notion", "Notion", { status: "needs_auth" })];
  let fail = true;
  extra = (call) =>
    call.method === "GET" && call.path === "/connectors" && fail
      ? { status: 500, body: { detail: "down" } }
      : undefined;
  await mount();
  assert.match(document.body.textContent ?? "", /Couldn't load your connectors/);
  // With no sign-in known, reconnect still opens the key form on the row.
  await click(byLabel("Reconnect Notion"));
  assert.ok(row("ds-notion").querySelector('[data-dataset-form="notion"]'));
  fail = false;
  links = [link("notion", { oauth_available: true })];
  await click(byLabel("Retry"));
  assert.doesNotMatch(document.body.textContent ?? "", /Couldn't load your connectors/);
});

void test("a failed credential delete after the row delete shows the error and the link row, which retries", async () => {
  connections = [dataset("notion", "Notion")];
  const linked = link("notion", { oauth_available: true, connected: true, status: "connected" });
  links = [linked];
  let credentialFails = true;
  extra = (call) => {
    if (call.method !== "DELETE") return undefined;
    if (call.path === "/mcp/connections/ds-notion") {
      connections = [];
      return { status: 204, body: null };
    }
    if (credentialFails) return { status: 500, body: { detail: "vault down" } };
    links = [link("notion", { oauth_available: true })];
    return { body: { connectors: links } };
  };
  await mount();
  await click(byLabel("Disconnect Notion"));
  await confirmDialog();
  await React.act(flush);
  assert.equal(toastErrors.length, 1);
  // The row is gone and the token is still stored: the link row shows it and retries.
  assert.ok(!document.querySelector('[data-mcp-connection="ds-notion"]'));
  assert.ok(!document.querySelector('[role="dialog"]'));
  assert.match(linkRow("notion").textContent ?? "", /Connected/);
  credentialFails = false;
  await click(byLabel("Disconnect Notion"));
  await confirmDialog();
  assert.deepEqual(
    calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    ["/mcp/connections/ds-notion", "/connectors/notion", "/connectors/notion"],
  );
  assert.ok(!document.querySelector('[data-dataset-link="notion"]'));
});

void test("mergeMacConnections keeps dataset rows, marks old remote rows and drops replaced ones", () => {
  const ds = dataset("langfuse", "Langfuse");
  const oldTavily = connection({
    id: "old-t",
    name: "tavily",
    server_url: "https://mcp.tavily.com/mcp",
  });
  const oldExa = connection({ id: "old-e", name: "exa", server_url: "https://mcp.exa.ai/mcp" });
  const oldLinear = connection({ id: "old-l" });
  const hostedExa = connection({ id: "h-e", name: "exa", server_url: "https://mcp.exa.ai/mcp" });
  const hostedLinear = connection({ id: "h-l", status: "pending" });
  const hostedDataset = dataset("notion", "Notion", { id: "h-ds" });
  const { rows, stale } = mergeMacConnections(
    [ds, oldTavily, oldExa, oldLinear],
    [hostedExa, hostedLinear, hostedDataset],
  );
  assert.deepEqual(
    rows.map((c) => [c.id, Boolean(c.legacy)]),
    [
      ["ds-langfuse", false],
      ["old-t", true],
      ["h-e", false],
      ["h-l", false],
    ],
  );
  // Only an old row whose hosted row is connected goes; a pending hosted row only hides it.
  assert.deepEqual(
    stale.map((c) => c.id),
    ["old-e"],
  );
  // An unlinked Mac marks every remote row to connect again.
  assert.deepEqual(
    mergeMacConnections([oldTavily], null).rows.map((c) => c.legacy),
    [true],
  );
});

void test("linked mac: an old Mac row shows 'Connect again to sync' and its Connect adds it on hosted", async () => {
  fakeMac();
  macConnections = [
    connection({
      id: "old-t",
      name: "tavily",
      title: "Tavily",
      server_url: "https://mcp.tavily.com/mcp",
    }),
  ];
  connections = [];
  presets = [
    { name: "tavily", title: "Tavily", url: "https://mcp.tavily.com/mcp", connected: false },
  ];
  extra = (call) => {
    if (call.method !== "POST" || call.path !== "/mcp/connections") return undefined;
    const fresh = connection({
      id: "h-t",
      name: "tavily",
      title: "Tavily",
      status: "pending",
      server_url: "https://mcp.tavily.com/mcp",
    });
    connections = [fresh];
    return { body: { connection: fresh, authorize_url: "https://mcp.tavily.com/auth" } };
  };
  await mount();
  const old = row("old-t");
  assert.match(old.textContent ?? "", /Connect again to sync/);
  assert.ok(!old.querySelector('[role="switch"]'), "an old row has no on/off switch");
  // The directory is read from hosted; the old row's name hides its preset.
  assert.ok(calls.some((c) => c.hosted && c.path === "/mcp/connections/directory"));
  assert.ok(!document.querySelector('[aria-label="Connect Tavily"]'));
  await click(byLabel("Reconnect Tavily"));
  const post = calls.find((c) => c.method === "POST");
  assert.ok(post?.hosted, "the add goes to the hosted account");
  assert.deepEqual(post?.body, { preset: "tavily", client: "mac" });
  assert.equal(calls.filter((c) => c.method === "DELETE").length, 0, "no silent delete");
  assert.ok(!document.querySelector('[data-mcp-connection="old-t"]'));
  assert.match(row("h-t").textContent ?? "", /Not connected/);
});

void test("linked mac: a load after the hosted row connects deletes the old Mac row", async () => {
  fakeMac();
  macConnections = [
    connection({
      id: "old-t",
      name: "tavily",
      title: "Tavily",
      server_url: "https://mcp.tavily.com/mcp",
    }),
  ];
  connections = [
    connection({
      id: "h-t",
      name: "tavily",
      title: "Tavily",
      server_url: "https://mcp.tavily.com/mcp",
    }),
  ];
  extra = (call) => (call.method === "DELETE" ? { status: 204, body: null } : undefined);
  await mount();
  const deletes = calls.filter((c) => c.method === "DELETE");
  assert.deepEqual(
    deletes.map((c) => [c.path, c.hosted]),
    [["/mcp/connections/old-t", false]],
  );
  assert.ok(!document.querySelector('[data-mcp-connection="old-t"]'));
  assert.match(row("h-t").textContent ?? "", /Connected/);
});

void test("linked mac: a failed hosted read still shows the Mac's own rows and deletes nothing", async () => {
  fakeMac();
  macConnections = [
    dataset("postgres", "PostgreSQL"),
    connection({
      id: "old-t",
      name: "tavily",
      title: "Tavily",
      server_url: "https://mcp.tavily.com/mcp",
    }),
  ];
  extra = (call) =>
    call.hosted && call.method === "GET" && call.path === "/mcp/connections"
      ? { status: 503, body: { detail: "down" } }
      : undefined;
  await mount();
  assert.ok(
    calls.some((c) => c.hosted && c.path === "/mcp/connections"),
    "the hosted read ran",
  );
  assert.ok(!calls.some((c) => c.method === "DELETE"), "no delete");
  assert.match(row("old-t").textContent ?? "", /Connect again to sync/);
  assert.match(document.body.textContent ?? "", /PostgreSQL/);
});

void test("linked mac: an old preset row offers no connect until the hosted directory loads", async () => {
  fakeMac();
  macConnections = [
    connection({
      id: "old-n",
      name: "notion",
      title: "Notion",
      server_url: "https://mcp.notion.com/mcp",
    }),
  ];
  connections = [];
  // Without the presets the add would go as a custom "notion", which hosted refuses as reserved.
  extra = (call) =>
    call.hosted && call.path === "/mcp/connections/directory"
      ? { status: 503, body: { detail: "down" } }
      : undefined;
  await mount();
  assert.ok(calls.some((c) => c.hosted && c.path === "/mcp/connections/directory"));
  assert.match(row("old-n").textContent ?? "", /Connect again to sync/);
  assert.ok(!document.querySelector('[aria-label="Reconnect Notion"]'), "no connect yet");
  assert.ok(!calls.some((c) => c.method === "POST"), "no add request");
});

void test("unlinked mac: remote servers ask to sign in; old rows and dataset rows still show", async () => {
  testWindow.__APP_ENV__ = { localMode: true };
  macConnections = [
    dataset("langfuse", "Langfuse"),
    connection({
      id: "old-t",
      name: "tavily",
      title: "Tavily",
      server_url: "https://mcp.tavily.com/mcp",
    }),
  ];
  presets = [
    { name: "linear", title: "Linear", url: "https://mcp.linear.app/mcp", connected: false },
  ];
  await mount();
  assert.match(
    document.body.textContent ?? "",
    /Sign in to add remote servers\. They are the same on this computer and on the web\./,
  );
  assert.ok(buttonByText("Sign in to sync"));
  assert.ok(!document.querySelector('[aria-label="Connect Linear"]'), "no remote presets");
  assert.ok(!calls.some((c) => c.hosted), "no hosted call without a link");
  assert.match(row("old-t").textContent ?? "", /Connect again to sync/);
  assert.ok(
    !document.querySelector('[aria-label="Reconnect Tavily"]'),
    "no connect before sign-in",
  );
  assert.ok(row("ds-langfuse"));
});

const DIRECTORY: McpDirectoryEntry[] = [
  {
    name: "linear",
    title: "Linear",
    url: "https://mcp.linear.app/mcp",
    connected: false,
    category: "issues",
  },
  {
    name: "neon",
    title: "Neon",
    url: "https://mcp.neon.tech/mcp",
    connected: false,
    category: "data",
  },
  {
    name: "newer",
    title: "Newer",
    url: "https://mcp.newer.example/mcp",
    connected: false,
    category: "from-a-newer-backend",
  },
];
const directoryIds = () =>
  [...document.querySelectorAll("[data-mcp-connect]")].map((el) =>
    el.getAttribute("data-mcp-connect"),
  );

void test("the directory groups servers by category and the search filters them", async () => {
  connections = [];
  presets = DIRECTORY;
  await mount();
  const headings = [...document.querySelectorAll("h4")].map((h) => h.textContent);
  assert.deepEqual(headings, ["Issues and projects", "Databases", "Monitoring"]);
  assert.deepEqual(directoryIds(), ["newer", "linear", "neon", "langfuse"]);

  const search = byLabel("Search servers");
  await type(search, " NEO ");
  assert.deepEqual(directoryIds(), ["neon"]);
  // A category name finds its servers.
  await type(search, "projects");
  assert.deepEqual(directoryIds(), ["linear"]);
  await type(search, "zzz");
  assert.deepEqual(directoryIds(), []);
  assert.match(document.body.textContent ?? "", /No server matches your search/);

  await click(byLabel("Clear the search"));
  assert.equal((search as HTMLInputElement).value, "");
  assert.deepEqual(directoryIds(), ["newer", "linear", "neon", "langfuse"]);
});

void test("the directory bones keep the groups of the last visit", async () => {
  connections = [];
  presets = DIRECTORY;
  await mount();
  unmount?.();
  unmount = null;
  extra = (call) =>
    call.path === "/mcp/connections" || call.path === "/mcp/connections/directory"
      ? { body: {}, wait: new Promise(() => {}) }
      : undefined;
  const page = await mount();
  const bones = [...page.querySelectorAll('[aria-hidden="true"] ul.grid')];
  assert.deepEqual(
    bones.map((list) => list.children.length),
    [1, 1, 1, 1],
  );
  // The server of an unknown category shows with no heading.
  assert.deepEqual(
    bones.map((list) => list.parentElement!.children.length),
    [1, 2, 2, 2],
  );
});

void test("a first load shows one progress line at a time, and an error teaches no time", async () => {
  for (const status of [200, 500]) {
    dom.window.localStorage.clear();
    resetLayoutHintsForTests();
    try {
      connections = [connection()];
      presets = DIRECTORY;
      let answerList: () => void = () => {};
      let answerDirectory: () => void = () => {};
      const list = new Promise<void>((done) => (answerList = done));
      const directory = new Promise<void>((done) => (answerDirectory = done));
      extra = (call) => {
        if (call.path === "/mcp/connections") return { body: { connections }, wait: list };
        if (call.path === "/mcp/connections/directory")
          return { status, body: { presets }, wait: directory };
        return undefined;
      };
      const page = await mount();
      const lines = () => [...page.querySelectorAll("[role=progressbar]")];
      assert.equal(lines().length, 0);
      await skipFiveSeconds();
      assert.equal(lines().length, 1);
      assert.ok(!lines()[0]!.closest("[role=status]"));
      answerList();
      await React.act(flush);
      assert.ok(row(LINEAR_ID));
      assert.equal(lines().length, 1, "now the directory shows its own");
      assert.ok(expectedWait("connectors:list"));
      answerDirectory();
      await React.act(flush);
      assert.equal(lines().length, 0);
      assert.equal(expectedWait("connectors:directory") !== null, status === 200);
    } finally {
      mock.restoreAll();
      unmount?.();
      unmount = null;
    }
  }
});

void test("with nothing connected the list says so and still offers the directory", async () => {
  connections = [];
  presets = DIRECTORY;
  await mount();
  assert.match(document.body.textContent ?? "", /No servers connected/);
  assert.ok(byLabel("Connect Linear"));
});

void test("a directory that does not load shows an error and a retry", async () => {
  connections = [];
  presets = DIRECTORY;
  let down = true;
  extra = (call) =>
    down && call.path === "/mcp/connections/directory" ? { status: 500, body: {} } : undefined;
  await mount();
  assert.match(document.body.textContent ?? "", /The list of servers did not load/);
  down = false;
  await click(byLabel("Retry"));
  assert.ok(byLabel("Connect Linear"));
  assert.doesNotMatch(document.body.textContent ?? "", /The list of servers did not load/);
});

void test("a custom server takes its name from the URL until the user edits it", async () => {
  connections = [connection({ id: SENTRY_ID, name: "acme", title: "acme" })];
  await mount();
  await click(buttonByText("Add a server"));
  const name = document.getElementById("mcp-custom-name") as HTMLInputElement;
  const url = document.getElementById("mcp-custom-url")!;
  await type(url, "https://mcp.acme.com/mcp");
  assert.equal(name.value, "acme-2");
  await type(name, "mine");
  await type(url, "https://mcp.other.com/mcp");
  assert.equal(name.value, "mine");
});

void test("a custom server that fails keeps its form and shows the error there", async () => {
  connections = [];
  extra = (call) =>
    call.method === "POST"
      ? { status: 400, body: { detail: { code: "mcp_connection.oauth_unsupported" } } }
      : undefined;
  await mount();
  await click(buttonByText("Add a server"));
  await type(document.getElementById("mcp-custom-url")!, "https://mcp.acme.com/mcp");
  await click(buttonByText("Connect"));
  assert.ok(document.getElementById("mcp-custom-url"));
  assert.ok(document.querySelector('section [role="alert"]')?.textContent);
  assert.deepEqual(toastErrors, []);
  assert.equal(opened[0]!.tab.closed, true);
});

void test("an access key connects at once, opens no tab and does not stay on the page", async () => {
  connections = [];
  extra = (call) => {
    if (call.method !== "POST") return undefined;
    connections = [connection({ id: SENTRY_ID, name: "acme", title: "acme", uses_key: true })];
    return { body: { connection: connections[0], authorize_url: null } };
  };
  await mount();
  await click(buttonByText("Add a server"));
  await type(document.getElementById("mcp-custom-url")!, "https://mcp.acme.com/mcp");
  const key = document.getElementById("mcp-custom-key") as HTMLInputElement;
  assert.equal(key.type, "password");
  await type(key, "fake-key-for-test");
  await click(buttonByText("Connect"));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, {
    name: "acme",
    url: "https://mcp.acme.com/mcp",
    client: "web",
    credentials: { token: "fake-key-for-test" },
  });
  assert.equal(opened.length, 0);
  assert.match(row(SENTRY_ID).textContent ?? "", /Connected/);
  await click(buttonByText("Add a server"));
  assert.equal((document.getElementById("mcp-custom-key") as HTMLInputElement).value, "");
  assert.ok(!logged.some((line) => line.includes("fake-key-for-test")));
});

void test("a row with a refused key asks for a new key in place of a sign-in", async () => {
  const keyed = connection({
    id: SENTRY_ID,
    name: "acme",
    title: "acme",
    server_url: "https://mcp.acme.com/mcp",
    status: "needs_auth",
    uses_key: true,
  });
  connections = [keyed];
  extra = (call) => {
    if (call.method !== "POST") return undefined;
    connections = [{ ...keyed, status: "connected" }];
    return { body: { connection: connections[0], authorize_url: null } };
  };
  await mount();
  await click(byLabel("Reconnect acme"));
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  assert.ok(row(SENTRY_ID).querySelector("#mcp-custom-key"));
  await type(document.getElementById("mcp-custom-key")!, "fake-new-key");
  await click(buttonByText("Connect"));
  const post = calls.find((c) => c.method === "POST");
  assert.equal(post?.path, "/mcp/connections");
  assert.deepEqual(post?.body, {
    name: "acme",
    url: "https://mcp.acme.com/mcp",
    client: "web",
    credentials: { token: "fake-new-key" },
  });
  assert.match(row(SENTRY_ID).textContent ?? "", /Connected/);
});

const NOTES_URL = "https://mcp.notes.example/mcp";
const MOVE_NOTES = "Move notes to your account";
const NOTES_PATH = "/local/mcp/servers/notes";

function macServer(over: Partial<LocalMcpServer> = {}): LocalMcpServer {
  return {
    name: "notes",
    type: "http",
    command: null,
    args: [],
    env: [],
    url: NOTES_URL,
    enabled: true,
    source: "Cursor",
    secret_names: [],
    bearer_token_env_var: null,
    headers: {},
    headers_helper: null,
    scopes: null,
    oauth_resource: null,
    oauth: null,
    enabled_tools: null,
    disabled_tools: [],
    tool_approvals: {},
    status: "needs_auth",
    error: null,
    tools: null,
    authorization_url: null,
    ...over,
  };
}

const notesConnection = (over: Partial<McpConnection> = {}) =>
  connection({ name: "notes", title: "Notes", server_url: NOTES_URL, status: "pending", ...over });

/**
 * A linked Mac that runs `servers`. The account starts and finishes a sign-in;
 * `answer` runs first and can replace an answer.
 */
function fakeMacServers(servers: LocalMcpServer[], answer: typeof extra = () => undefined) {
  const send = fakeMac();
  connections = [];
  const state = { servers };
  extra = (call) => {
    const custom = answer(call);
    if (custom) return custom;
    if (call.method === "GET" && call.path === "/local/mcp/servers")
      return { body: { servers: state.servers } };
    if (call.method === "DELETE" && call.path.startsWith("/local/mcp/servers/")) {
      state.servers = state.servers.filter((s) => !call.path.endsWith(`/${s.name}`));
      return { status: 204, body: null };
    }
    if (call.method === "POST" && call.path === "/mcp/connections") {
      const { tool_approvals } = call.body as Partial<McpConnection>;
      connections = [notesConnection({ tool_approvals })];
      return { body: { connection: connections[0], authorize_url: "https://notes.example/auth" } };
    }
    if (call.method === "POST" && call.path === `/mcp/connections/${LINEAR_ID}/finish`) {
      connections = [notesConnection({ status: "connected" })];
      return { body: connections[0] };
    }
    return undefined;
  };
  return { send, state };
}

const macRow = (name = "notes") =>
  document.querySelector<HTMLElement>(`[data-local-mcp-server="${name}"]`);
const deletes = () => calls.filter((c) => c.method === "DELETE").map((c) => c.path);
const signedIn: McpDesktopCallback = {
  status: "authorized",
  connection: LINEAR_ID,
  handle: "move-handle",
  error: null,
};

void test("mac: account, dataset and Mac servers share one list with one add button", async () => {
  fakeMacServers([macServer(), macServer({ name: "files" })]);
  connections = [connection()];
  macConnections = [dataset("langfuse", "Langfuse")];
  await mount();
  const rows = [row(LINEAR_ID), row("ds-langfuse"), macRow(), macRow("files")];
  assert.ok(rows[0]?.parentElement);
  assert.ok(rows.every((el) => el?.parentElement === rows[0]?.parentElement));
  const adds = [...document.querySelectorAll("button")].filter((b) =>
    /Add a server/.test(b.getAttribute("aria-label") ?? b.textContent ?? ""),
  );
  assert.equal(adds.length, 1);
});

void test("mac: the first load waits for the Mac's list, so its rows push nothing down", async () => {
  let answer: () => void = () => {};
  const wait = new Promise<void>((done) => (answer = done));
  fakeMacServers([macServer()], (call) =>
    call.method === "GET" && call.path === "/local/mcp/servers"
      ? { body: { servers: [macServer()] }, wait }
      : undefined,
  );
  connections = [connection()];
  presets = [
    { name: "sentry", title: "Sentry", url: "https://mcp.sentry.dev/mcp", connected: false },
  ];
  await mount();
  assert.ok(!document.querySelector(`[data-mcp-connection="${LINEAR_ID}"]`));
  // The servers to add have their own bones, so their cards wait with the list.
  assert.doesNotMatch(document.body.textContent ?? "", /Sentry/);
  answer();
  await React.act(flush);
  assert.match(document.body.textContent ?? "", /Sentry/);
  assert.ok(row(LINEAR_ID));
  assert.ok(macRow());
});

void test("move to the account: the Mac server goes only after the sign-in ends", async () => {
  const { send } = fakeMacServers([macServer()]);
  await mount();
  await click(byLabel(MOVE_NOTES));
  const start = calls.find((c) => c.method === "POST");
  assert.ok(start?.hosted);
  assert.deepEqual(start?.body, {
    name: "notes",
    url: NOTES_URL,
    client: "mac",
    tool_approvals: { "*": "prompt" },
    must_be_new: true,
  });
  assert.deepEqual(
    opened.map((o) => o.args[0]),
    ["https://notes.example/auth"],
  );
  assert.deepEqual(deletes(), [], "the sign-in is still open");
  assert.ok(macRow());

  await send(signedIn);
  assert.deepEqual(deletes(), [NOTES_PATH]);
  assert.ok(!macRow());
  assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
  assert.deepEqual(toastErrors, []);
});

void test("move to the account: a preset goes by its name", async () => {
  fakeMacServers([macServer()]);
  presets = [{ name: "notes", title: "Notes", url: NOTES_URL, connected: false }];
  await mount();
  await click(byLabel(MOVE_NOTES));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, {
    preset: "notes",
    client: "mac",
    tool_approvals: { "*": "prompt" },
    must_be_new: true,
  });
});

void test("move to the account: each tool keeps its mode, and every other tool still asks", async () => {
  const modes = { write: "approve", read: "auto", list: "prompt", "*": "auto" } as const;
  const { send } = fakeMacServers([macServer({ tool_approvals: { ...modes } })]);
  await mount();
  await click(byLabel(MOVE_NOTES));
  const body = calls.find((c) => c.method === "POST")?.body as { tool_approvals: unknown };
  // The account reads "*" as the mode of every other tool, so a tool with that name cannot loosen it.
  assert.deepEqual(body.tool_approvals, { ...modes, "*": "prompt" });
  await send(signedIn);
  assert.deepEqual(deletes(), [NOTES_PATH]);
  assert.deepEqual(toastErrors, []);
});

for (const [kind, status, authorize_url] of [
  ["with a sign-in", "pending", "https://notes.example/auth"],
  ["with no sign-in", "connected", null],
] as Array<[string, string, string | null]>) {
  void test(`move to the account: an account that does not take the modes gets the server off, ${kind}`, async () => {
    fakeMacServers([macServer({ tool_approvals: { write: "approve" } })], (call) => {
      if (call.method === "POST" && call.path === "/mcp/connections") {
        connections = [notesConnection({ status, tool_approvals: { "*": "auto" } })];
        return { body: { connection: connections[0], authorize_url } };
      }
      if (call.method === "PATCH" && call.path === `/mcp/connections/${LINEAR_ID}`) {
        connections = [{ ...connections[0]!, enabled: false }];
        return { body: connections[0] };
      }
      return undefined;
    });
    await mount();
    await click(byLabel(MOVE_NOTES));
    const patch = calls.find((c) => c.method === "PATCH");
    assert.ok(patch?.hosted);
    assert.deepEqual(patch?.body, { enabled: false });
    assert.match(row(LINEAR_ID).textContent ?? "", /Off/);
    assert.equal(opened.length, 0, "no sign-in starts");
    assert.equal(toastErrors.length, 1);
    assert.deepEqual(deletes(), []);
    // One row for the server; its Mac copy is not removed.
    assert.ok(!macRow());
  });
}

void test("move to the account: a server that needs no sign-in moves at once", async () => {
  const tool_approvals = { "*": "prompt" } as const;
  fakeMacServers([macServer()], (call) => {
    if (call.method !== "POST" || call.path !== "/mcp/connections") return undefined;
    connections = [notesConnection({ status: "connected", tool_approvals })];
    return { body: { connection: connections[0], authorize_url: null } };
  });
  await mount();
  await click(byLabel(MOVE_NOTES));
  assert.deepEqual(deletes(), [NOTES_PATH]);
  assert.ok(!macRow());
  assert.equal(opened.length, 0);
});

void test("move to the account: a failed start keeps the Mac server and shows the error", async () => {
  fakeMacServers([macServer()], (call) =>
    call.method === "POST" && call.path === "/mcp/connections"
      ? { status: 502, body: { detail: "no answer" } }
      : undefined,
  );
  await mount();
  await click(byLabel(MOVE_NOTES));
  assert.deepEqual(deletes(), []);
  assert.ok(macRow());
  assert.equal(toastErrors.length, 1);
  assert.equal(opened.length, 0);
  assert.ok(byLabel(MOVE_NOTES), "the user can try again");
});

void test("move to the account: a cancelled sign-in keeps the Mac server, and a later one ends the move", async () => {
  const { send } = fakeMacServers([macServer()], (call) =>
    call.method === "POST" && call.path === `/mcp/connections/${LINEAR_ID}/reconnect`
      ? { body: { connection: notesConnection(), authorize_url: "https://notes.example/again" } }
      : undefined,
  );
  await mount();
  await click(byLabel(MOVE_NOTES));
  await send({
    status: "failed",
    connection: LINEAR_ID,
    handle: null,
    error: "mcp_connection.declined",
  });
  assert.deepEqual(deletes(), []);
  assert.ok(macRow());

  await click(byLabel("Connect Notes"));
  assert.ok(calls.some((c) => c.path === `/mcp/connections/${LINEAR_ID}/reconnect`));
  assert.deepEqual(deletes(), []);
  await send(signedIn);
  assert.deepEqual(deletes(), [NOTES_PATH]);
  assert.ok(!macRow());
});

void test("move to the account: a sign-in that ends while the list is closed ends the move at the next open", async () => {
  const { send } = fakeMacServers([macServer()]);
  await mount();
  await click(byLabel(MOVE_NOTES));
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
  await send(signedIn);
  assert.deepEqual(deletes(), []);

  await mount();
  assert.deepEqual(deletes(), [NOTES_PATH]);
  assert.ok(!macRow());
});

const isAccountList = (call: Call) =>
  call.hosted && call.method === "GET" && call.path === "/mcp/connections";
const changes = () => calls.filter((c) => c.method !== "GET");

for (const when of ["at the click", "from the first load"]) {
  void test(`move to the account: an account list that cannot be read ${when} changes nothing`, async () => {
    let failed = when === "from the first load";
    fakeMacServers([macServer()], (call) =>
      failed && isAccountList(call) ? { status: 503, body: {} } : undefined,
    );
    connections = [notesConnection({ status: "connected" })];
    if (!failed) connections = [];
    await mount();
    failed = true;
    const move = document.querySelector<HTMLElement>(`[aria-label="${MOVE_NOTES}"]`);
    if (move) {
      await click(move);
      assert.equal(toastErrors.length, 1);
    }
    assert.ok(move || when === "from the first load");
    assert.deepEqual(changes(), []);
    assert.ok(macRow());
    assert.equal(opened.length, 0);
  });
}

void test("move to the account: a connection that another device added is not changed, and the list shows it", async () => {
  fakeMacServers([macServer()]);
  await mount();
  connections = [notesConnection({ status: "connected", tool_approvals: { "*": "auto" } })];
  await click(byLabel(MOVE_NOTES));
  await React.act(flush);
  assert.deepEqual(changes(), []);
  assert.equal(toastErrors.length, 1);
  assert.match(toastErrors[0]!, /notes/);
  // The account and the Mac hold the same server, so the list shows it once.
  assert.ok(!macRow());
  assert.match(row(LINEAR_ID).textContent ?? "", /Connected/);
});

void test("move to the account: an answer for another URL is not turned off and ends no Mac server", async () => {
  fakeMacServers([macServer()], (call) => {
    if (call.method !== "POST" || call.path !== "/mcp/connections") return undefined;
    connections = [notesConnection({ status: "connected", server_url: "https://old.example/mcp" })];
    return { body: { connection: connections[0], authorize_url: null } };
  });
  await mount();
  await click(byLabel(MOVE_NOTES));
  await React.act(flush);
  assert.deepEqual(
    changes().map((c) => c.method),
    ["POST"],
  );
  assert.equal(toastErrors.length, 1);
  assert.ok(macRow());
});

for (const [account, mac] of [
  [{ "*": "prompt" }, { write: "prompt" }],
  [{ "*": "prompt", write: "prompt" }, {}],
] as Array<[McpConnection["tool_approvals"], LocalMcpServer["tool_approvals"]]>) {
  void test(`move to the account: a mode that equals the default counts as the same, ${JSON.stringify(account)}`, async () => {
    fakeMacServers([macServer({ tool_approvals: mac })], (call) => {
      if (call.method !== "POST" || call.path !== "/mcp/connections") return undefined;
      connections = [notesConnection({ status: "connected", tool_approvals: account })];
      return { body: { connection: connections[0], authorize_url: null } };
    });
    await mount();
    await click(byLabel(MOVE_NOTES));
    assert.deepEqual(deletes(), [NOTES_PATH]);
    assert.deepEqual(toastErrors, []);
  });
}

const leaveList = () => {
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
};

for (const [says, now] of [
  ["cannot be read", null],
  ["has no such connection", []],
  [
    "has another connection for the same URL",
    [notesConnection({ id: GITHUB_ID, status: "connected" })],
  ],
  ["says that it needs a sign-in", [notesConnection({ status: "needs_auth" })]],
  ["has it off", [notesConnection({ status: "connected", enabled: false })]],
  [
    "has it for another URL",
    [notesConnection({ status: "connected", server_url: "https://b.test" })],
  ],
] as Array<[string, McpConnection[] | null]>) {
  void test(`move to the account: the Mac server stays when the account ${says} at the end`, async () => {
    let reads = 0;
    let wrong = true;
    const { send } = fakeMacServers([macServer()], (call) => {
      if (!isAccountList(call) || !connections.some((c) => c.status === "connected"))
        return undefined;
      reads += 1;
      // The screen's own read is good and then old: the account changed after it.
      if (!wrong || reads === 1) return undefined;
      return now ? { body: { connections: now } } : { status: 503, body: {} };
    });
    await mount();
    await click(byLabel(MOVE_NOTES));
    leaveList();
    await send(signedIn);
    await mount();
    await React.act(flush);
    assert.equal(reads, 2);
    assert.deepEqual(deletes(), []);
    assert.ok(macRow());

    leaveList();
    wrong = false;
    await mount();
    await React.act(flush);
    assert.deepEqual(deletes(), [NOTES_PATH], "the move ends when the account is good again");
  });
}

void test("move to the account: a failed removal keeps the Mac server, shows one error and does not repeat", async () => {
  const { send } = fakeMacServers([macServer()], (call) =>
    call.method === "DELETE" ? { status: 500, body: { detail: "no" } } : undefined,
  );
  await mount();
  await click(byLabel(MOVE_NOTES));
  await send(signedIn);
  await React.act(flush);
  assert.deepEqual(deletes(), [NOTES_PATH]);
  // The account and the Mac hold the same server, so the list shows it once.
  assert.ok(!macRow());
  assert.equal(toastErrors.length, 1);
});

void test("move to the account: a list read that began before the removal does not bring the row back", async () => {
  let answer: () => void = () => {};
  const wait = new Promise<void>((done) => (answer = done));
  let ended = false;
  const { send } = fakeMacServers([macServer()], (call) => {
    if (call.path.endsWith("/finish")) ended = true;
    // The end of the sign-in reloads the list; that first read still holds the server.
    if (!ended || call.method !== "GET" || call.path !== "/local/mcp/servers") return undefined;
    ended = false;
    return { body: { servers: [macServer()] }, wait };
  });
  await mount();
  await click(byLabel(MOVE_NOTES));
  await send(signedIn);
  assert.deepEqual(deletes(), [NOTES_PATH]);
  assert.ok(!macRow());
  answer();
  await React.act(flush);
  assert.ok(!macRow());
});

for (const [change, over] of [
  ["turned off", { enabled: false }],
  ["limited to some tools", { enabled_tools: ["read"] }],
  ["sent to another URL", { url: "https://other.example/mcp" }],
  ["given a stricter tool mode", { tool_approvals: { write: "approve" } }],
] as Array<[string, Partial<LocalMcpServer>]>) {
  void test(`move to the account: a Mac server that is ${change} during the sign-in stays`, async () => {
    const { send, state } = fakeMacServers([macServer()]);
    await mount();
    await click(byLabel(MOVE_NOTES));
    unmount?.();
    unmount = null;
    document.body.innerHTML = "";
    state.servers = [macServer(over)];
    await send(signedIn);
    await mount();
    assert.deepEqual(deletes(), []);
    assert.ok(macRow());
  });
}

void test("move to the account: a change on the Mac that the open list does not show yet keeps the server", async () => {
  let ended = false;
  const { send, state } = fakeMacServers([macServer()], (call) => {
    if (call.path.endsWith("/finish")) ended = true;
    // The list's own read at the end of the sign-in never comes back.
    if (!ended || call.method !== "GET" || call.path !== "/local/mcp/servers") return undefined;
    ended = false;
    return { body: { servers: [] }, wait: new Promise<void>(() => {}) };
  });
  await mount();
  await click(byLabel(MOVE_NOTES));
  state.servers = [macServer({ enabled_tools: ["read"] })];
  await send(signedIn);
  await React.act(flush);
  assert.deepEqual(deletes(), []);
  // The account and the Mac hold the same server, so the list shows it once.
  assert.ok(!macRow());
});

void test("move to the account: a list that changes during the last check removes the Mac server once", async () => {
  const release: Array<() => void> = [];
  const held = () => new Promise<void>((done) => release.push(done));
  let accountReads = 0;
  let macReads = 0;
  const { send } = fakeMacServers([macServer()], (call) => {
    if (!connections.some((c) => c.status === "connected") || call.method !== "GET")
      return undefined;
    if (isAccountList(call) && ++accountReads > 1) return { body: { connections }, wait: held() };
    if (call.path === "/local/mcp/servers" && ++macReads === 1)
      return { body: { servers: [macServer()] }, wait: held() };
    return undefined;
  });
  await mount();
  await click(byLabel(MOVE_NOTES));
  await send(signedIn);
  await React.act(flush);
  assert.deepEqual(deletes(), []);
  // Each answer changes what the list shows, while the check can still wait for the next one.
  while (release.length > 0) {
    release.shift()?.();
    await React.act(flush);
  }
  assert.deepEqual(deletes(), [NOTES_PATH]);
  assert.equal(accountReads, 2);
});

void test("move to the account: a Mac list that loads only on the second try still ends the move", async () => {
  let failed = false;
  const { send } = fakeMacServers([macServer()], (call) =>
    failed && call.method === "GET" && call.path === "/local/mcp/servers"
      ? { status: 503, body: {} }
      : undefined,
  );
  await mount();
  await click(byLabel(MOVE_NOTES));
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
  failed = true;
  await send(signedIn);
  await mount();
  assert.deepEqual(deletes(), []);
  failed = false;
  await click(byLabel("Retry"));
  await React.act(flush);
  assert.deepEqual(deletes(), [NOTES_PATH]);
});

void test("a Mac server that the user adds after a hand removal is not part of an old move", async () => {
  const { send, state } = fakeMacServers([macServer()]);
  await mount();
  await click(byLabel(MOVE_NOTES));
  await click(byLabel("Remove notes"));
  await click(buttonByText("Remove"));
  assert.ok(!macRow());
  await send(signedIn);
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
  calls = [];
  state.servers = [macServer({ source: null })];
  await mount();
  assert.deepEqual(deletes(), []);
  // The account and the Mac hold the same server, so the list shows it once.
  assert.ok(!macRow());
});

void test("the account takes only a server that needs nothing but its URL and has no limits", async () => {
  const cases: Array<[string, Partial<LocalMcpServer>, boolean]> = [
    ["plain", {}, true],
    ["ask-each", { tool_approvals: { write: "prompt" } }, true],
    ["off", { enabled: false }, false],
    ["allowlist", { enabled_tools: ["read"] }, false],
    ["no-tools", { enabled_tools: [] }, false],
    ["denylist", { disabled_tools: ["write"] }, false],
    ["blocked-tool", { tool_approvals: { write: "approve" } }, true],
    ["auto-tool", { tool_approvals: { write: "auto" } }, true],
    ["keychain-key", { secret_names: ["Authorization"] }, false],
    ["bearer", { bearer_token_env_var: "NOTES_TOKEN" }, false],
    ["header", { headers: { "X-Team": "a" } }, false],
    ["header-command", { headers_helper: "print-headers" }, false],
    ["scopes", { scopes: ["read"] }, false],
    ["resource", { oauth_resource: "https://notes.example" }, false],
    ["oauth-client", { oauth: { client_id: "abc" } }, false],
    ["this-mac", { url: "http://localhost:3000/mcp" }, false],
    ["command", { type: "stdio", command: "npx", url: null }, false],
  ];
  fakeMacServers(cases.map(([name, over]) => macServer({ name, ...over })));
  await mount();
  for (const [name, , movable] of cases) {
    assert.ok(macRow(name), name);
    const action = document.querySelector(`[aria-label="Move ${name} to your account"]`);
    assert.equal(action !== null, movable, name);
  }
});

void test("a server whose name the account already has, and an unlinked Mac, offer no move", async () => {
  fakeMacServers([macServer()]);
  connections = [notesConnection({ status: "connected" })];
  await mount();
  // The account and the Mac hold the same server, so the list shows it once.
  assert.ok(!macRow());
  assert.ok(!document.querySelector(`[aria-label="${MOVE_NOTES}"]`));
  assert.deepEqual(deletes(), [], "only a started move removes a Mac server");
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";

  dom.window.localStorage.clear();
  connections = [];
  await mount();
  assert.ok(macRow());
  assert.ok(!document.querySelector(`[aria-label="${MOVE_NOTES}"]`));
});

void test("a row that the search hides goes at once, and a removed row fades", async () => {
  const faded: Element[] = [];
  const proto = dom.window.Element.prototype;
  const before = proto.animate;
  proto.animate = function (this: Element) {
    faded.push(this);
    return { cancel() {} } as unknown as Animation;
  } as typeof proto.animate;
  try {
    connections = [
      connection(),
      connection({
        id: SENTRY_ID,
        name: "acme",
        title: "acme",
        server_url: "https://a.example/mcp",
      }),
    ];
    extra = (call) => {
      if (call.method !== "DELETE") return undefined;
      connections = connections.slice(1);
      return { status: 204, body: null };
    };
    await mount();
    await type(byLabel("Search your servers"), "acme");
    await React.act(flush);
    assert.ok(!document.querySelector(`[data-mcp-connection="${LINEAR_ID}"]`));
    assert.deepEqual(faded, []);
    await type(byLabel("Search your servers"), "");
    const leaving = row(LINEAR_ID);
    await click(byLabel("Disconnect Linear"));
    await click(
      [...document.querySelectorAll<HTMLElement>('[role="dialog"] button')].find(
        (b) => b.textContent?.trim() === "Disconnect",
      )!,
    );
    assert.deepEqual(faded, [leaving]);
  } finally {
    proto.animate = before;
  }
});

const pageDialog = () => document.querySelector<HTMLElement>('[role="dialog"]');
const chips = () => [...document.querySelectorAll<HTMLElement>("[data-marquee-item]")];
const chipIds = () => [...new Set(chips().map((el) => el.dataset.marqueeItem))].sort();
// The page is gone, and then it gives the focus back.
const closed = () => React.act(flush);

void test("the band shows logos in colour once each, and a click opens the server's page", async () => {
  connections = [connection()];
  const brands = ["linear", "exa", "sentry", "stripe", "cloudflare", "cloudflare_docs"];
  presets = [...brands, "supabase", "vercel", "railway", "newer"].map((name) => ({
    name,
    title: name,
    url: `https://${name}.example/mcp`,
    connected: false,
  }));
  await mount();
  assert.deepEqual(chipIds(), [
    "cloudflare",
    "exa",
    "huggingface",
    "langfuse",
    "linear",
    "sentry",
    "stripe",
    "supabase",
  ]);

  // The last button of a server is a repeated one: the focus returns to its first button.
  const exa = chips().filter((el) => el.dataset.marqueeItem === "exa");
  await click(exa.at(-1)!);
  assert.match(pageDialog()?.textContent ?? "", /exa\.example/);
  assert.match(pageDialog()?.textContent ?? "", /Not connected/);
  assert.ok(buttonByText("Connect"));
  await click(byLabel("Back"));
  await closed();
  assert.ok(!pageDialog());
  assert.equal(document.activeElement, exa[0]);

  await click(chips().find((el) => el.dataset.marqueeItem === "linear")!);
  assert.match(pageDialog()?.textContent ?? "", /Connected/);
  await click(buttonByText("Show in list"));
  await closed();
  assert.ok(!pageDialog());
  assert.equal(document.activeElement, row(LINEAR_ID));
});

void test("a directory card opens the page, whose action connects or opens the key form", async () => {
  connections = [];
  presets = DIRECTORY;
  extra = (call) => {
    if (call.method !== "POST") return undefined;
    connections = [connection()];
    return { body: { connection: connections[0], authorize_url: null } };
  };
  await mount();
  const card = (id: string) =>
    document
      .querySelector(`[data-mcp-connect="${id}"]`)!
      .closest("li")!
      .querySelector<HTMLElement>("button:not([data-mcp-connect])")!;

  await click(card("langfuse"));
  assert.match(pageDialog()?.textContent ?? "", /Monitoring/);
  await click(buttonByText("Add key"));
  await closed();
  assert.ok(!pageDialog());
  const form = document.querySelector('[data-dataset-form="langfuse"]');
  assert.ok(form?.contains(document.activeElement), "the form has the focus");

  await click(card("linear"));
  assert.match(pageDialog()?.textContent ?? "", /Issues and projects/);
  await click(buttonByText("Connect"));
  assert.deepEqual(calls.find((c) => c.method === "POST")?.body, {
    preset: "linear",
    client: "web",
  });
  // The page stays open and shows the new state.
  assert.match(pageDialog()?.textContent ?? "", /Connected/);
  assert.ok(buttonByText("Show in list"));
});

const pageText = () => pageDialog()?.textContent ?? "";
const pageButtons = () =>
  [...(pageDialog()?.querySelectorAll("button") ?? [])].map((b) => b.textContent?.trim());
const brands = (): McpDirectoryEntry[] =>
  ["linear", "exa", "sentry", "stripe", "cloudflare", "supabase", "vercel", "railway"].map(
    (name) => ({ name, title: name, url: `https://${name}.example/mcp`, connected: false }),
  );
const openLogo = (id: string) => click(chips().find((el) => el.dataset.marqueeItem === id)!);
const READS = {
  connections: "/mcp/connections",
  links: "/connectors",
  "Mac servers": "/local/mcp/servers",
};

for (const [list, path] of Object.entries(READS)) {
  void test(`while the ${list} load, a connector's page shows no state and no action`, async () => {
    let answer = () => {};
    const wait = new Promise<void>((done) => (answer = done));
    const held: typeof extra = (call) => {
      if (call.method !== "GET" || call.path !== path) return undefined;
      if (path === READS.links) return { body: { connectors: links }, wait };
      return path === READS.connections
        ? { body: { connections: [connection()] }, wait }
        : {
            body: {
              servers: [macServer({ url: "https://linear.example/mcp", status: "connected" })],
            },
            wait,
          };
    };
    if (path === READS["Mac servers"]) fakeMacServers([], held);
    else extra = held;
    connections = [];
    presets = brands();
    await mount();
    await openLogo("linear");
    assert.match(pageText(), /linear\.example/);
    assert.equal(pageDialog()?.querySelector("[role=status]")?.textContent, "Loading…");
    assert.doesNotMatch(pageText(), /onnect|Unknown/);
    assert.deepEqual(pageButtons(), [""], "only Back");

    answer();
    await React.act(flush);
    await React.act(flush);
    assert.ok(!pageDialog()?.querySelector("[role=status]"));
    if (path === READS.links) assert.match(pageText(), /Not connected/);
    else assert.match(pageText(), /Connected/);
  });
}

for (const [list, path, id, action] of [
  ["connections", READS.connections, "linear", undefined],
  ["links", READS.links, "langfuse", "Add key"],
  ["Mac servers", READS["Mac servers"], "linear", "Connect"],
] as const) {
  void test(`after a failed load of the ${list}, a connector's state is unknown`, async () => {
    const down: typeof extra = (call) =>
      call.method === "GET" && call.path === path ? { status: 500, body: {} } : undefined;
    if (path === READS["Mac servers"]) fakeMacServers([], down);
    else extra = down;
    connections = [];
    presets = brands();
    await mount();
    await openLogo(id);
    assert.match(pageText(), /Unknown/);
    assert.doesNotMatch(pageText(), /Not connected/);
    assert.deepEqual(pageButtons(), action ? ["", action] : [""]);
  });
}

void test("a Mac server of the same service does not stop the connect of the account", async () => {
  const url = "https://mcp.notion.com/mcp";
  fakeMacServers([macServer({ name: "notion", url, status: "connected" })]);
  presets = [{ name: "notion", title: "Notion", url, connected: false }];
  await mount();
  await click(
    document
      .querySelector('[data-mcp-connect="notion"]')!
      .closest("li")!
      .querySelector<HTMLElement>("button:not([data-mcp-connect])")!,
  );
  assert.match(pageText(), /Not connected/);
  assert.ok(macRow("notion"), "the Mac server keeps its own row");
  await click(buttonByText("Connect"));
  const post = calls.find((c) => c.method === "POST");
  assert.equal(post?.path, "/mcp/connections");
  assert.ok(post?.hosted);
  assert.deepEqual(post?.body, { preset: "notion", client: "mac" });
});

void test("signing out keeps the row and asks for a new sign-in", async () => {
  connections = [
    connection({ signed_in: true }),
    connection({ id: SENTRY_ID, name: "acme", title: "Acme", uses_key: true, signed_in: false }),
  ];
  extra = (call) =>
    call.path.endsWith("/logout")
      ? { body: connection({ status: "needs_auth", signed_in: false }) }
      : undefined;
  await mount();
  assert.equal(document.querySelector('[aria-label="Sign out of Acme"]'), null, "a key has none");
  await click(byLabel("Sign out of Linear"));
  const post = calls.find((c) => c.method === "POST");
  assert.equal(post?.path, `/mcp/connections/${LINEAR_ID}/logout`);
  assert.ok(row(LINEAR_ID), "the row stays");
  assert.equal(document.querySelector('[aria-label="Sign out of Linear"]'), null);
});

void test("mac: the filter shows only local servers or only remote ones", async () => {
  fakeMacServers([
    macServer(),
    macServer({ name: "digup", type: "stdio", command: "python", url: null }),
  ]);
  connections = [connection()];
  await mount();
  const trigger = () => document.querySelector<HTMLElement>("[data-place-menu]")!;
  const pick = async (place: string) => {
    await React.act(async () => {
      trigger().dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      );
    });
    await React.act(flush);
    const option = document.querySelector<HTMLElement>(`[data-place="${place}"]`);
    assert.ok(option, `no option ${place}`);
    await click(option);
    assert.equal(document.querySelector("[data-place]"), null, "the menu closes");
  };
  const seen = () => [
    document.querySelector(`[data-mcp-connection="${LINEAR_ID}"]`) !== null,
    macRow() !== null,
    macRow("digup") !== null,
  ];
  assert.deepEqual(seen(), [true, true, true]);
  await pick("local");
  assert.equal(trigger().getAttribute("aria-label"), "Where the server runs: Local");
  assert.deepEqual(seen(), [false, false, true]);
  await pick("remote");
  assert.equal(trigger().getAttribute("aria-label"), "Where the server runs: Remote");
  assert.deepEqual(seen(), [true, true, false]);
  await pick("all");
  assert.equal(trigger().getAttribute("aria-label"), "Where the server runs: All");
  assert.deepEqual(seen(), [true, true, true]);
});

void test("the filter is absent when every server is remote", async () => {
  connections = [connection()];
  await mount();
  assert.equal(document.querySelector("[data-place-menu]"), null);
});
