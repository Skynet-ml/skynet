/* Settings > Chat on a mounted page. chat-tab.render.test.ts spawns it through jiti. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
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
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  KeyboardEvent: dom.window.KeyboardEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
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
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

const engine = { on: true, policy: null as unknown, fails: false, reads: 0, puts: [] as string[] };
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  if (path.includes("keep-awake")) {
    engine.puts.push(String(init?.body));
    return Response.json({ on: false });
  }
  if (path.endsWith("/managedPolicy/get")) {
    engine.reads += 1;
    return engine.fails
      ? Response.json({ detail: { code: "unavailable" } }, { status: 503 })
      : Response.json({ result: engine.policy });
  }
  if (path.includes("/local/")) return Response.json({ on: engine.on, ready: engine.on, state: engine.on ? "ready" : "off" });
  throw new Error(`unexpected request ${path}`);
}) as typeof fetch;

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { DEFAULT_DEVICE_PREFS, readDevicePrefs, setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { ManagedRow } = await import("./ManagedRow");
const { isLocked } = await import("../lib/policy-store");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { PolicyReadNote } = await import("./PolicyReadNote");
const { useAllowedModes } = await import("../hooks/use-limits");
const { useManagedPolicy } = await import("../hooks/use-managed-policy");
const { allowedModes, clampMode, cliPolicy } = await import("../lib/limits");
const { ChatModeControl } = await import("@/features/agent-panel/components/ChatModeControl");
const { LocalServerRow } = await import("@/features/connectors/components/LocalMcpServers");

const SERVER = { name: "docs", type: "http", url: "https://docs.example.test", command: null, args: [], env: [], enabled: true, status: "connected", tools: [], tool_approvals: {}, source: null, error: null } as never;

/** The mode button as the composer mounts it, with a user who saved Full access. */
function Modes() {
  const { allowed, policy } = useAllowedModes();
  const [picked, setPicked] = React.useState<(typeof allowed)[number]>("full_access");
  return <ChatModeControl mode={clampMode(picked, allowed)} modes={allowed} policy={policy} onChange={setPicked} />;
}

const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
});
after(() => dom.window.close());

function Page() {
  const locked = useManagedPolicy("mcpServers") !== null;
  return (
    <>
      <ManagedRow paths={["promptSuggestionsEnabled"]}>
        <button type="button" aria-label="locked" />
      </ManagedRow>
      <ManagedRow paths={["limits.telemetry"]}>
        <button type="button" aria-label="usage data" />
      </ManagedRow>
      <PolicyReadNote />
      <Modes />
      <LocalServerRow server={SERVER} busy={false} locked={locked} onConnect={() => {}} onMove={() => {}} onChange={() => {}} onRemoved={() => {}} />
    </>
  );
}

async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider><Page /></TooltipProvider>,
    ),
  );
  await React.act(() => new Promise<void>((r) => setTimeout(r, 50)));
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return container;
}

void test("a locked row is off, names the organization and shows the value of the organization", async () => {
  setDevicePrefs({ suggestions: true });
  engine.policy = {
    organization: "Example Org",
    supportUrl: "https://help.example.test",
    lockedSettings: ["promptSuggestionsEnabled", "keepAwakeWhileAgentsWork"],
    values: { promptSuggestionsEnabled: false, keepAwakeWhileAgentsWork: false },
    limits: {},
  };
  const view = await mount();
  const sets = view.querySelectorAll("fieldset");
  assert.equal(sets.length, 1);
  assert.equal(sets[0]!.disabled, true);
  assert.ok(sets[0]!.querySelector("[aria-label=locked]"));
  assert.match(view.textContent, /Example Org/);
  assert.equal(view.querySelector("a")?.getAttribute("href"), "https://help.example.test");
  assert.equal(readDevicePrefs().suggestions, false);
  assert.equal(engine.puts.length, 1);
});

void test("a help page that is no web address is no link", async () => {
  engine.policy = { organization: "Example Org", supportUrl: "javascript:alert(1)", lockedSettings: ["promptSuggestionsEnabled"], values: {}, limits: {} };
  const view = await mount();
  assert.match(view.textContent, /Example Org/);
  assert.equal(view.querySelector("a"), null);
});

void test("without a policy the rows stay as they are", async () => {
  engine.policy = null;
  assert.equal((await mount()).querySelector("fieldset"), null);
});

void test("a lock covers its own path, the paths below it and the paths above it", () => {
  assert.equal(isLocked(["mcpServers.docs"], "mcpServers"), true);
  assert.equal(isLocked(["mcpServers"], "mcpServers.docs"), true);
  assert.equal(isLocked(["mcpServers"], "mcpServersOther"), false);
});

void test("a limit of the organization turns the usage data off and locks its row", async () => {
  setDevicePrefs({ localUsageData: "all" } as never);
  engine.policy = { organization: "Example Org", lockedSettings: [], values: {}, limits: { telemetry: false } };
  const view = await mount();
  assert.ok(view.querySelector("fieldset [aria-label='usage data']"));
  assert.equal(readDevicePrefs().localUsageData, "off");
});

void test("the mode button stays under the ceiling and steps only through the allowed modes", async () => {
  engine.policy = { organization: "Example Org", lockedSettings: [], values: {}, limits: { maxRuntimeMode: "auto-accept-edits" } };
  const view = await mount();
  const button = () => view.querySelector<HTMLButtonElement>("button[aria-label*='ode'], button[aria-label*='ermission']")!;
  const first = button().getAttribute("aria-label");
  await React.act(async () => button().click());
  const second = button().getAttribute("aria-label");
  await React.act(async () => button().click());
  assert.notEqual(first, second);
  assert.equal(button().getAttribute("aria-label"), first);
  const summary = (lockedSettings: string[], values: object, limits: object) => ({ organization: "Example Org", lockedSettings, values, limits }) as never;
  assert.deepEqual(allowedModes(summary(["defaultRuntimeMode"], { defaultRuntimeMode: "auto" }, {})), ["auto"]);
  assert.equal(allowedModes(null).length, 4);
});

void test("locked MCP servers show their state but no switch, move, or removal", async () => {
  engine.policy = null;
  const free = await mount();
  const rowOf = (view: HTMLElement) => view.querySelector<HTMLElement>("[data-local-mcp-server=docs]")!;
  assert.equal(rowOf(free).querySelector<HTMLButtonElement>("[role=switch]")!.disabled, false);
  const all = rowOf(free).querySelectorAll("button").length;
  await roots.pop()!();
  engine.policy = { organization: "Example Org", lockedSettings: ["mcpServers"], values: {}, limits: {} };
  const locked = await mount();
  assert.equal(rowOf(locked).querySelector<HTMLButtonElement>("[role=switch]")!.disabled, true);
  assert.equal(rowOf(locked).querySelectorAll("button").length, all - 2);
});

void test("a policy names the CLIs it refuses and the account fields it locks", () => {
  const policy = {
    organization: "Example Org",
    lockedSettings: [],
    values: {},
    limits: { allowedDrivers: ["codex"], lockedInstanceFields: { codex: ["config.binaryPath", "environment.HOME"] } },
  } as never;
  const codex = cliPolicy(policy, "codex-cli");
  assert.equal(codex.refused, null);
  assert.equal(codex.field("program")?.organization, "Example Org");
  assert.ok(codex.field("env"));
  assert.equal(codex.field("launchFlags"), null);
  assert.ok(cliPolicy(policy, "claude-code").refused);
  assert.ok(cliPolicy(policy, "acp:some-agent").refused);
  assert.equal(cliPolicy({ organization: "Example Org", lockedSettings: ["providerInstances"], values: {}, limits: {} } as never, "pi").locked?.organization, "Example Org");
});

void test("a failed read says that a lock can be missing, and the retry clears the note", async () => {
  engine.policy = null;
  engine.fails = true;
  const view = await mount();
  assert.ok(view.querySelector("[role=alert]"));
  engine.fails = false;
  await React.act(async () => {
    view.querySelector<HTMLButtonElement>("[role=alert] button")!.click();
    await new Promise<void>((r) => setTimeout(r, 50));
  });
  assert.equal(view.querySelector("[role=alert]"), null);
});
